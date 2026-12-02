
import ipaddress

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    status,
)
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.dependencies import get_current_user
from backend.app.core.security import (
    DUMMY_PASSWORD_HASH,
    hash_password,
    verify_password,
)
from backend.app.database.session import get_db
from backend.app.models import User
from backend.app.schemas.auth import InitialSetupRequest, LoginRequest
from backend.app.services.auth.login_rate_limiter import (
    InvalidClientIPError,
    check_login_rate_limit,
    lock_login_rate_limit_buckets,
    record_failed_login,
    reset_identity_failures,
)
from backend.app.services.auth.session_manager import (
    create_session,
    revoke_session,
)


router = APIRouter()

bearer_scheme = HTTPBearer(auto_error=False)


@router.post("/setup", status_code=status.HTTP_201_CREATED)
def initial_setup(
    data: InitialSetupRequest,
    db: Session = Depends(get_db),
):
    with db.begin():
        # Prevent simultaneous setup requests.
        db.execute(text("SELECT pg_advisory_xact_lock(782341)"))

        existing_user = db.scalar(
            select(func.count()).select_from(User)
        )

        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Initial account has already been created.",
            )

        user = User(
            username=data.username,
            email=data.email,
            password_hash=hash_password(data.password),
        )

        db.add(user)
        db.flush()

        return {
            "message": "Initial account created successfully.",
            "user": {
                "id": user.id,
                "username": user.username,
                "email": user.email,
            },
        }


def _normalize_ip(
    value: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    ip_obj = ipaddress.ip_address(value)
    if ip_obj.version == 6 and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _is_trusted_proxy(ip_str: str) -> bool:
    if not settings.TRUSTED_PROXIES:
        return False
    try:
        ip_obj = _normalize_ip(ip_str)
    except ValueError:
        return False
    for entry in settings.TRUSTED_PROXIES:
        network = ipaddress.ip_network(entry, strict=False)
        if ip_obj.version == network.version and ip_obj in network:
            return True
    return False


def _resolve_client_ip(request: Request) -> str:
    if request.client is None or not request.client.host:
        raise InvalidClientIPError("Unable to determine client address.")

    peer_ip = request.client.host
    if not _is_trusted_proxy(peer_ip):
        return peer_ip

    forwarded_for = request.headers.get("x-forwarded-for")
    if not forwarded_for or not forwarded_for.strip():
        return peer_ip

    # Walk right-to-left so client-injected leftmost entries cannot bypass rate limits.
    hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
    if not hops:
        return peer_ip

    for hop in reversed(hops):
        try:
            parsed_hop = _normalize_ip(hop)
        except ValueError:
            # A malformed chain cannot establish a client identity. Keep rate
            # limiting on the trusted direct peer rather than trusting a
            # partially parsed, potentially ambiguous header.
            return peer_ip
        if not _is_trusted_proxy(str(parsed_hop)):
            return str(parsed_hop)

    # Every forwarded hop is inside a trusted-proxy range, so the header does
    # not identify an untrusted client. Do not promote its leftmost value.
    return peer_ip


@router.post("/login")
def login(
    data: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    if request.client is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unable to determine client address.",
        )

    response_error: HTTPException | None = None
    try:
        client_ip = _resolve_client_ip(request)
        db.begin()
        lock_login_rate_limit_buckets(db, data.username, client_ip)
        retry_after = check_login_rate_limit(db, data.username, client_ip)
        if retry_after is not None:
            response_error = HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many login attempts. Please try again later.",
                headers={"Retry-After": str(retry_after)},
            )
            db.rollback()
        else:
            user = db.scalar(
                select(User).where(User.username == data.username)
            )
            password_hash = (
                user.password_hash if user is not None else DUMMY_PASSWORD_HASH
            )
            password_valid = verify_password(data.password, password_hash)

            if user is None or not password_valid:
                record_failed_login(db, data.username, client_ip)
                db.commit()
                response_error = HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid username or password.",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            else:
                reset_identity_failures(db, data.username, client_ip)
                token, _ = create_session(db, user.id)
                db.commit()
    except InvalidClientIPError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unable to determine client address.",
        ) from None
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service temporarily unavailable.",
        ) from None
    except Exception:
        db.rollback()
        raise

    if response_error is not None:
        raise response_error

    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": settings.SESSION_TTL_HOURS * 3600,
    }


@router.get("/me")
def get_owner_profile(
    current_user: User = Depends(get_current_user),
):
    return {
        "id": current_user.id,
        "username": current_user.username,
        "email": current_user.email,
        "authenticated": True,
    }


@router.post("/logout")
def logout(
    credentials: HTTPAuthorizationCredentials | None = Depends(
        bearer_scheme
    ),
    db: Session = Depends(get_db),
):
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        revoked = revoke_session(db, credentials.credentials)

        if not revoked:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired session.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        db.commit()
    except HTTPException:
        raise
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service temporarily unavailable.",
        ) from None
    except Exception:
        db.rollback()
        raise

    return {
        "message": "Successfully logged out."
    }
