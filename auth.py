from jose import JWTError, jwt
from datetime import datetime, timedelta
from fastapi import Cookie, HTTPException
from fastapi.security import OAuth2PasswordBearer

from connect import SECRET_KEY, ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES, pwd_context, fake_users_db


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/token")


def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)


def authenticate_user(username: str, password: str):
    user = fake_users_db.get(username)
    if not user or not verify_password(password, user["hashed_password"]):
        return None
    return user


def create_access_token(data: dict):
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    data.update({"exp": expire})
    return jwt.encode(data, SECRET_KEY, algorithm=ALGORITHM)


def require_admin_session(access_token: str | None = Cookie(default=None)) -> None:
    invalid_session = HTTPException(status_code=401, detail="Invalid admin session")
    if not access_token or not access_token.startswith("Bearer "):
        raise invalid_session

    try:
        claims = jwt.decode(
            access_token.removeprefix("Bearer "),
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"require_exp": True, "require_sub": True},
        )
    except JWTError as exc:
        raise invalid_session from exc

    if claims["sub"] not in fake_users_db:
        raise invalid_session

