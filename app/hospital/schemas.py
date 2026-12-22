from datetime import datetime
from typing import Annotated, Any, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from .security import check_password_strength

# Політика пароля застосовується при створенні/зміні (вхід приймає будь-який рядок).
# Параметри за замовчуванням збігаються з Settings.password_min_*; жорсткіші значення задаються в налаштуваннях через
# set_password_policy() під час старту застосунку.
_policy = {"min_length": 12, "min_score": 3}


def set_password_policy(min_length: int, min_score: int) -> None:
    _policy.update(min_length=min_length, min_score=min_score)


def _strong(value: str) -> str:
    check_password_strength(value, _policy["min_length"], _policy["min_score"])
    return value


StrongPassword = Annotated[str, Field(max_length=128), AfterValidator(_strong)]
Username = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9]+$")
RoomNumber = Field(ge=1, le=5)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UserCreate(Strict):
    username: str = Username
    email: EmailStr
    password: StrongPassword


class AdminAddRequest(UserCreate):
    hospital_id: Optional[int] = None  # None = суперадмін


class AdminDeleteRequest(Strict):
    email: EmailStr
    password: str  # пароль адміністратора, що виконує дію


class HospitalAddRequest(Strict):
    name: str = Field(min_length=1, max_length=200)
    address: str = Field(min_length=1, max_length=400)
    metadata: Optional[dict[str, Any]] = None


class HospitalRemoveRequest(Strict):
    hospital_id: int


class HospitalResponse(BaseModel):
    id: int
    name: str
    address: str
    metadata: dict[str, Any]


class StaffAddRequest(UserCreate):
    hospital_id: int
    position: str = Field(min_length=1, max_length=100)


class StaffUpdateRequest(Strict):
    hospital_id: Optional[int] = None
    position: Optional[str] = None
    fired_at: Optional[datetime] = None


class StaffRemoveRequest(Strict):
    staff_id: int


class QueueAddRequest(Strict):
    hospital_id: int
    doctor_id: int
    room_number: int = RoomNumber


class QueueRemoveRequest(QueueAddRequest):
    pass


class RoomStatusUpdateRequest(Strict):
    hospital_id: int
    doctor_id: int
    room_number: int = RoomNumber
    is_active: bool
    reason: str = Field(default="", max_length=300)


class StaffCompleteRequest(Strict):
    hospital_id: int
    doctor_id: int
    room_number: int = RoomNumber
    patient_id: Optional[int] = None
    visit_notes: str = Field(max_length=10000)
    diagnosis: Optional[str] = Field(default=None, max_length=2000)
    prescription: Optional[str] = Field(default=None, max_length=2000)


class QueuePositionResponse(BaseModel):
    position: int
    queue_length: int
    estimated_wait_minutes: int


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str
    role: str
    hospital_id: Optional[int]
    position: Optional[str]
    hired_at: Optional[datetime]
    fired_at: Optional[datetime]
    created_at: datetime
    mfa_enabled: bool = False


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    refresh_token: Optional[str] = None


class RefreshRequest(Strict):
    refresh_token: str


class LogoutRequest(Strict):
    refresh_token: Optional[str] = None


class UsernameUpdateRequest(Strict):
    new_username: str = Username


class PasswordUpdateRequest(Strict):
    old_password: str
    new_password: StrongPassword


class EmailUpdateRequest(Strict):
    new_email: EmailStr
    password: str


class AccountDeleteRequest(Strict):
    password: str


class MfaEnableRequest(Strict):
    otp: str


class MfaDisableRequest(Strict):
    password: str
    otp: str


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str
