from pydantic import BaseModel


class ProfileOut(BaseModel):
    id: str
    email: str
    full_name: str | None = None
    role: str
    is_active: bool = True


class RecruiterCreate(BaseModel):
    email: str
    password: str
    full_name: str


class UserUpdate(BaseModel):
    is_active: bool | None = None
    full_name: str | None = None
