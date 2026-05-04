from sqlalchemy import Column, Integer, String, Enum, DECIMAL, JSON, DateTime, ForeignKeyConstraint
from sqlalchemy.orm import reconstructor
from database import Base


class User(Base):
    __tablename__ = 'users'
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True)
    email = Column(String(50), unique=True)
    password_hash = Column(String(50))
    created_at = Column(DateTime)


class Build(Base):
    __tablename__ = 'build'
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer)
    name = Column(String(50))
    total_price = Column(DECIMAL)
    total_wattage = Column(DECIMAL)
    created_at = Column(DateTime)
    shared_guid = Column(String(100))
    __table_args__ = (
        ForeignKeyConstraint(["user_id"], ["users.id"]),
    )


class BuildComponents(Base):
    __tablename__ = 'build_components'
    build_id = Column(Integer, primary_key=True)
    component_id = Column(Integer, primary_key=True)
    quantity = Column(Integer)
    __table_args__ = (
        ForeignKeyConstraint(["build_id"], ["build.id"]),
        ForeignKeyConstraint(["component_id"], ["products.id"]),
    )


class Products(Base):
    __tablename__ = 'products'
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), unique=True)
    type = Column(Enum("CPU", "Motherboard", "GPU", "RAM", "Storage", "PSU", "Cooler", "Case", "OS", "Monitor", name="product_type"), index=True)
    manufacturer = Column(String(50))
    price = Column(DECIMAL)
    tdp = Column(Integer)
    wattage = Column(Integer, nullable=True)
    socket = Column(String(50))
    chipset = Column(String(50))
    form_factor = Column(String(50))
    ram_type = Column(String(50))
    ram_speed = Column(String(50))
    ram_slots = Column(Integer)
    max_ram_capacity = Column(Integer)
    storage_type = Column(String(50))
    storage_capacity = Column(Integer)
    power_connectors = Column(String(100))
    image_url = Column(String(200))
    specs = Column(JSON, nullable=True)
    created_at = Column(DateTime)
    updated_at = Column(DateTime)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.compatibility_issues = []   # transient, not stored

    @reconstructor
    def init_on_load(self):
        self.compatibility_issues = []