import secrets

from fastapi import Depends, Header, HTTPException, status

from app.config import Settings, get_settings


async def require_token(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    """Bearer-token guard. Constant-time compare so the token can't be probed."""
    prefix = "Bearer "
    if not authorization or not authorization.startswith(prefix):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not secrets.compare_digest(authorization[len(prefix) :], settings.api_token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="bad token")
