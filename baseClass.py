from pydantic import BaseModel
from typing import Optional
from decimal import Decimal
from datetime import datetime


class UserBase(BaseModel):
    username: str
    email: str
    password_hash: str
    created_at: Optional[datetime] = None

class LoginRequest(BaseModel):
    username: str
    password_hash: str

class BuildBase(BaseModel):
    user_id: Optional[int] = None
    name: str
    total_price: Decimal = Decimal("0")
    total_wattage: Decimal = Decimal("0")
    shared_guid: Optional[str] = None
    created_at: Optional[datetime] = None

class BuildComponentsBase(BaseModel):
    build_id: int
    component_id: int
    quantity: int = 1


class ProductsBase(BaseModel):
    name: str
    type: str
    manufacturer: Optional[str] = None
    price: Optional[Decimal] = None
    tdp: Optional[int] = None
    wattage: Optional[int] = None
    socket: Optional[str] = None
    chipset: Optional[str] = None
    form_factor: Optional[str] = None
    ram_type: Optional[str] = None
    ram_speed: Optional[str] = None
    ram_slots: Optional[int] = None
    max_ram_capacity: Optional[int] = None
    storage_type: Optional[str] = None
    storage_capacity: Optional[int] = None
    power_connectors: Optional[str] = None
    image_url: Optional[str] = None
    specs: Optional[dict] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
