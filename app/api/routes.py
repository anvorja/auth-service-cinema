# app/api/routes.py
import hashlib
import logging
import re
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import decode_token, create_refresh_token, decode_refresh_token, jwks
from app.core import redis_client
from app.kafka.producer import enqueue, notify
from app.services.auth_service import AuthService
from pydantic import BaseModel as _BaseModel, EmailStr, Field
from app.schemas.auth import (
    UserRegister, UserLogin, Token, UserResponse,
    LogoutResponse, VerifyTokenResponse,
)
from app.api.dependencies import get_current_user, get_current_token
from app.models.user import User


class RefreshRequest(_BaseModel):
    refresh_token: str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(user_data: UserRegister, db: Session = Depends(get_db)):
    user = AuthService.register_user(db, user_data)
    return UserResponse.from_orm(user)


def _client_ip(request: Request) -> str:
    """La dirección que añadió el primero de nuestros proxies: las anteriores las puede inventar el cliente."""
    forwarded = [ip.strip() for ip in request.headers.get("x-forwarded-for", "").split(",") if ip.strip()]
    if forwarded:
        return forwarded[-min(settings.TRUSTED_PROXY_HOPS, len(forwarded))]
    return request.client.host if request.client else "unknown"


def _send_password_reset(db: Session, email: str) -> None:
    """Uno cada 15 minutos por cuenta. Si la cuenta no existe no hace nada, y quien lo pide no puede notarlo."""
    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if not user or not redis_client.claim_reset_email(email):
        return
    token = secrets.token_urlsafe(32)
    redis_client.store_password_reset_token(email, hashlib.sha256(token.encode()).hexdigest())
    enqueue(db, "auth.password_reset_requested", {
        "user_email": user.email,
        "customer_name": user.first_name,
        "reset_token": token,
    })
    db.commit()
    notify()


@router.post("/login", response_model=Token)
def login(request: Request, login_data: UserLogin, db: Session = Depends(get_db)):
    if not redis_client.register_login_attempt(login_data.email, _client_ip(request)):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Demasiados intentos. Espera 15 minutos o cambia tu contraseña con el correo que te enviamos.",
            headers={"Retry-After": str(redis_client.LOGIN_WINDOW_SECONDS)},
        )

    try:
        result = AuthService.login_user(db, login_data)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            attempts = redis_client.increment_email_attempt(login_data.email)

            if attempts >= redis_client.RESET_TRIGGER_ATTEMPTS:
                _send_password_reset(db, login_data.email)
                exc.detail = (
                    "Credenciales incorrectas. Por seguridad, hemos enviado un correo "
                    "electrónico para restablecer tu contraseña."
                )
            else:
                remaining = redis_client.RESET_TRIGGER_ATTEMPTS - attempts
                exc.detail = (
                    f"Credenciales incorrectas. "
                    f"Tras {remaining} intento(s) más se solicitará el cambio de contraseña."
                )
        raise

    redis_client.clear_login_attempts(login_data.email)
    redis_client.reset_email_attempts(login_data.email)
    user = result["user"]
    refresh_token = create_refresh_token(subject=user.email)
    # Se registra con los access de la cuenta para que «cerrar todas las sesiones» también lo invalide.
    refresh_payload = decode_token(refresh_token)
    redis_client.track_user_token(user.id, refresh_token, refresh_payload.get("exp", 0) if refresh_payload else 0)
    return {
        "access_token": result["access_token"],
        "refresh_token": refresh_token,
        "token_type": result["token_type"],
        "user": {
            "id": user.id,
            "email": user.email,
            "firstName": user.first_name,
            "lastName": user.last_name,
            "role": user.role.value,
            "phone": user.phone,
            "full_name": user.full_name,
            "is_active": user.is_active,
        },
    }


@router.post("/logout", response_model=LogoutResponse)
def logout(
    token: str = Depends(get_current_token),
    current_user: User = Depends(get_current_user),
):
    payload = decode_token(token)
    exp = payload.get("exp", 0) if payload else 0

    success = redis_client.blacklist_token(token, exp)
    if not success:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Error processing logout. Please try again.",
        )

    return LogoutResponse(
        message="Sesión cerrada exitosamente. Token invalidado inmediatamente.",
        user_id=current_user.id,
    )


@router.post("/logout-all")
def logout_all(current_user: User = Depends(get_current_user)):
    """
    Invalidate every active session for the current user by blacklisting
    all tracked tokens stored in Redis (Sorted Set user_tokens:<user_id>).
    """
    revoked = redis_client.revoke_all_user_tokens(current_user.id)
    return {
        "message": f"Todas las sesiones cerradas. {revoked} token(s) invalidado(s).",
        "user_id": current_user.id,
        "revoked_count": revoked,
    }


@router.post("/refresh")
def refresh_access_token(body: RefreshRequest, db: Session = Depends(get_db)):
    """
    Emite un nuevo access token usando un refresh token válido.
    No requiere Authorization header — el refresh token es la credencial.
    """
    credentials_exception = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Refresh token inválido o expirado. Inicia sesión de nuevo.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    user_email = decode_refresh_token(body.refresh_token)
    if not user_email:
        raise credentials_exception

    # Check refresh token not blacklisted (covers logout-all scenario)
    if redis_client.is_blacklisted(body.refresh_token):
        raise credentials_exception

    user = db.query(User).filter(User.email == user_email, User.is_active == True).first()
    if not user:
        raise credentials_exception

    from app.core.security import create_access_token, decode_token
    new_access_token = create_access_token(subject=user.email)
    payload = decode_token(new_access_token)
    exp = payload.get("exp", 0) if payload else 0
    redis_client.track_user_token(user.id, new_access_token, exp)

    return {
        "access_token": new_access_token,
        "token_type": "bearer",
    }


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return UserResponse.from_orm(current_user)


class PasswordChangeRequest(_BaseModel):
    current_password: str = Field(..., description="Contraseña actual")
    new_password: str = Field(..., min_length=6, description="Nueva contraseña (mínimo 6 caracteres)")


def _new_session(user: User) -> dict:
    """Un access y un refresh nuevos, registrados con la cuenta para que «cerrar todas las sesiones» los alcance."""
    from app.core.security import create_access_token
    access, refresh = create_access_token(subject=user.email), create_refresh_token(subject=user.email)
    for token in (access, refresh):
        payload = decode_token(token)
        redis_client.track_user_token(user.id, token, payload.get("exp", 0) if payload else 0)
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer"}


@router.put("/password")
def change_password(
    data: PasswordChangeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Cambiar contraseña. Requiere la contraseña actual para confirmar la identidad.
    Responsabilidad de auth-service porque es el dueño de las credenciales.

    Cierra todas las sesiones de la cuenta (las de otros dispositivos y esta) y devuelve una sesión nueva para quien la
    cambió: la UI guarda estos tokens en lugar de los de antes y sigue adentro. Quien la cambia porque alguien entró a
    su cuenta lo deja fuera.
    """
    from app.core.security import verify_password, get_password_hash
    if not verify_password(data.current_password, current_user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Contraseña actual incorrecta")
    current_user.password_hash = get_password_hash(data.new_password)
    db.commit()
    revoked = redis_client.revoke_all_user_tokens(current_user.id)
    logger.info("Password changed for user_id=%s; %s token(s) revoked", current_user.id, revoked)
    return _new_session(current_user)


@router.get("/jwks.json")
def public_keys(response: Response):
    """
    Las claves públicas con que los demás servicios validan los tokens (RS256). Son públicas: no sirven para
    firmar. Se pueden guardar 5 minutos.
    """
    response.headers["Cache-Control"] = "public, max-age=300"
    return jwks()


@router.get("/verify-token", response_model=VerifyTokenResponse)
def verify_token(current_user: User = Depends(get_current_user)):
    """
    Internal endpoint used by other services to validate tokens
    (includes blacklist check via Redis).
    """
    return VerifyTokenResponse(
        valid=True,
        user_id=current_user.id,
        email=current_user.email,
        role=current_user.role.value,
    )


# ---------------------------------------------------------------------------
# Password reset (token delivered by email after failed-login trigger)
# ---------------------------------------------------------------------------

_SPECIAL_CHARS_RE = re.compile(r'[!@#$%^&*()\-_=+\[\]{};:\'",.<>?/\\|`~]')


class PasswordResetConfirmRequest(_BaseModel):
    token: str = Field(..., description="Token de restablecimiento recibido por correo")
    new_password: str = Field(
        ...,
        min_length=8,
        description="Nueva contraseña (mín. 8 caracteres, mayúscula, número y carácter especial)",
    )


class PasswordResetRequest(_BaseModel):
    email: EmailStr


@router.post("/password-reset/request", status_code=status.HTTP_202_ACCEPTED)
def request_password_reset(data: PasswordResetRequest, db: Session = Depends(get_db)):
    """«¿Olvidaste tu contraseña?». Responde igual exista o no la cuenta."""
    _send_password_reset(db, data.email)
    return {"message": "Si esa cuenta existe, te enviamos un correo para cambiar la contraseña."}


@router.post("/password-reset/confirm")
def confirm_password_reset(
    data: PasswordResetConfirmRequest,
    db: Session = Depends(get_db),
):
    """
    Confirm a password reset using the single-use token received by email.
    The token is valid for 30 minutes and is invalidated immediately upon use.

    Password requirements: ≥8 characters, at least one uppercase letter,
    one digit, and one special character.
    """
    # Validate password strength
    pwd = data.new_password
    issues: list[str] = []
    if not re.search(r'[A-Z]', pwd):
        issues.append("al menos una letra mayúscula")
    if not re.search(r'[0-9]', pwd):
        issues.append("al menos un número")
    if not _SPECIAL_CHARS_RE.search(pwd):
        issues.append("al menos un carácter especial (!@#$%^&*...)")
    if issues:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"La contraseña no cumple los requisitos de seguridad: {', '.join(issues)}.",
        )

    # El enlace se consume aquí, después de validar la contraseña: una débil no lo gasta. Leerlo y borrarlo es un
    # solo paso, así que dos peticiones a la vez con el mismo enlace no pueden usarlo las dos.
    email = redis_client.consume_password_reset_token(hashlib.sha256(data.token.encode()).hexdigest())
    if not email:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "El enlace de restablecimiento es inválido o ha expirado.",
        )

    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if not user:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "El enlace de restablecimiento es inválido o ha expirado.",
        )

    from app.core.security import get_password_hash
    user.password_hash = get_password_hash(data.new_password)
    db.commit()

    # Quien cambia la contraseña porque cree que alguien entró a su cuenta debe dejarlo fuera: se cierran todas las
    # sesiones, como en logout-all (los access tokens y los refresh tokens).
    redis_client.revoke_all_user_tokens(user.id)
    redis_client.reset_email_attempts(email)
    redis_client.clear_login_attempts(email)
    logger.info("Password reset confirmed for user_id=%s", user.id)  # sin el correo: es un dato personal
    return {"message": "Contraseña restablecida exitosamente. Ya puedes iniciar sesión con tu nueva contraseña."}
