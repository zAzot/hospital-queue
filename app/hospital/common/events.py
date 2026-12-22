"""Єдині конструктори повідомлень реального часу."""
from typing import Any

ROOM_DEFAULT: dict[str, Any] = {"is_active": True, "reason": "", "updated_at": None}


def room_state(overrides: dict, doctor_id: int, room: int) -> dict:
    return overrides.get((doctor_id, room), ROOM_DEFAULT)


def queue_added(*, queue_id: int, user_id: int, username: str, room: int, length: int) -> dict:
    return {
        "type": "queue_update",
        "action": "add",
        "queue_id": queue_id,
        "user_id": user_id,
        "username": username,
        "room_number": room,
        "queue_length": length,
    }


def queue_removed(*, user_id: int, username: str, room: int) -> dict:
    return {"type": "queue_update", "action": "remove", "user_id": user_id, "username": username, "room_number": room}


def queue_completed(*, hospital_id: int, doctor_id: int, room: int) -> dict:
    return {
        "type": "queue_updated",
        "action": "completed",
        "hospital_id": hospital_id,
        "doctor_id": doctor_id,
        "room_number": room,
    }
