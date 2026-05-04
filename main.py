from fastapi import FastAPI, HTTPException, Depends, status, Query, Request
import logging
from typing import Annotated, Optional
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func
import models
from decimal import Decimal
from baseClass import UserBase, ProductsBase, BuildBase, BuildComponentsBase, LoginRequest
from database import engine, SessionLocal
from sqlalchemy.orm import Session
import threading
import subprocess
import sys, os

app = FastAPI()

origins = [
    "http://localhost:8080",
    "http://localhost:7113",
    "http://localhost:5118",
    "https://localhost:7077", # Common Blazor HTTPS port
    "http://localhost:5123",  # Common Blazor HTTP port
]

@app.middleware("http")
async def log_requests(request: Request, call_next):
    body = await request.body()
    logging.warning(f"[REQ] {request.method} {request.url} → {body.decode()}")
    response = await call_next(request)
    logging.warning(f"[RES] {response.status_code}")
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def run_scraper_on_startup():
    def scrape():
        import time
        # Wait a moment for the server to fully start
        time.sleep(3)
        subprocess.run(
            [sys.executable, "scraper.py", "--schedule"],
            cwd=os.path.dirname(os.path.abspath(__file__))
        )
    
    thread = threading.Thread(target=scrape, daemon=True)
    thread.start()
models.Base.metadata.create_all(bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

db_dependency = Annotated[Session, Depends(get_db)]

def get_effective_wattage(part) -> int:
    """Picks the best wattage value from inconsistent fields."""
    for val in [part.wattage, part.tdp]:
        if val and int(val) > 0:
            return int(val)
    # fallback: check specs dict if it has a wattage key
    if part.specs and isinstance(part.specs, dict):
        specs_w = part.specs.get("wattage")
        if specs_w and int(specs_w) > 0:
            return int(specs_w)
    return 0


# ---------------------------------------------------------------------------------------------------------------------------------------

# ─── Auth & User Management ───────────────────────────────────────────────────

from datetime import datetime

@app.post("/api/auth/register", status_code=status.HTTP_201_CREATED)
async def register(user: UserBase, db: db_dependency):
    user_data = user.dict()
    user_data["created_at"] = datetime.utcnow()
    new_user = models.User(**user_data)
    
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return new_user


@app.post("/api/auth/login", status_code=status.HTTP_200_OK)
async def login(user: LoginRequest, db: db_dependency):
    existing_user = db.query(models.User).filter(models.User.username == user.username).first()
    if existing_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return existing_user


@app.get("/api/auth/me", status_code=status.HTTP_200_OK)
async def get_me(user_id: int, db: db_dependency):
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@app.post("/api/auth/logout", status_code=status.HTTP_200_OK)
async def logout():
    return {"message": "Logged out successfully"}


# ─── Component Catalog ────────────────────────────────────────────────────────

@app.get("/api/components/", status_code=status.HTTP_200_OK)
async def get_components(
    db: db_dependency,
    type: Optional[str] = Query(None),
    manufacturer: Optional[str] = Query(None),
    min_price: Optional[float] = Query(None),
    max_price: Optional[float] = Query(None),
    socket: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    build_id: Optional[int] = Query(None),   # ← add this
):
    query = db.query(models.Products)
    if type:
        query = query.filter(func.lower(models.Products.type) == type.lower())
    if manufacturer:
        query = query.filter(func.lower(models.Products.manufacturer) == manufacturer.lower())
    if min_price:
        query = query.filter(models.Products.price >= min_price)
    if max_price:
        query = query.filter(models.Products.price <= max_price)
    if socket:
        query = query.filter(models.Products.socket == socket)
    if search:
        query = query.filter(models.Products.name.ilike(f"%{search}%"))
    parts = query.all()
    for p in parts:
        p.tdp = get_effective_wattage(p)

    # ── Compatibility hints against current build ─────────────────────────────
    if build_id:
        build_parts = _get_build_parts_map(build_id, db)
        for p in parts:
            p.compatibility_issues = _check_part_against_build(p, build_parts)
    
    return parts


def _get_build_parts_map(build_id: int, db) -> dict:
    """Returns {type_lower: product} for all components in a build."""
    entries = db.query(models.BuildComponents).filter(models.BuildComponents.build_id == build_id).all()
    result = {}
    for entry in entries:
        product = db.query(models.Products).filter(models.Products.id == entry.component_id).first()
        if product:
            result[product.type.lower()] = product
    return result


def _check_part_against_build(part: models.Products, build_parts: dict) -> list[str]:
    """Returns a list of human-readable incompatibility strings for a candidate part."""
    issues = []
    t = part.type.lower() if part.type else ""

    if t == "motherboard":
        cpu = build_parts.get("cpu")
        if cpu and cpu.socket and part.socket:
            if cpu.socket.strip().lower() != part.socket.strip().lower():
                issues.append(f"Socket mismatch with your CPU ({cpu.socket} vs {part.socket})")
        ram = build_parts.get("ram")
        if ram and ram.ram_type and part.ram_type:
            if ram.ram_type.strip().lower() != part.ram_type.strip().lower():
                issues.append(f"RAM type mismatch ({part.ram_type} board, {ram.ram_type} RAM selected)")

    elif t == "cpu":
        mb = build_parts.get("motherboard")
        if mb and mb.socket and part.socket:
            if mb.socket.strip().lower() != part.socket.strip().lower():
                issues.append(f"Socket mismatch with your Motherboard ({part.socket} vs {mb.socket})")

    elif t == "ram":
        mb = build_parts.get("motherboard")
        if mb and mb.ram_type and part.ram_type:
            if mb.ram_type.strip().lower() != part.ram_type.strip().lower():
                issues.append(f"RAM type not supported by Motherboard ({part.ram_type} vs {mb.ram_type})")

    elif t == "cooler":
        cpu = build_parts.get("cpu")
        if cpu and cpu.socket and part.socket:
            supported = [s.strip().lower() for s in part.socket.split(",")]
            if cpu.socket.strip().lower() not in supported:
                issues.append(f"May not fit your CPU socket ({cpu.socket})")

    elif t == "case":
        mb = build_parts.get("motherboard")
        if mb and mb.form_factor and part.form_factor:
            HIERARCHY = ["itx", "matx", "micro-atx", "atx", "e-atx"]
            def rank(ff):
                ff = ff.strip().lower().replace(" ", "")
                for i, n in enumerate(HIERARCHY):
                    if n in ff: return i
                return -1
            if rank(mb.form_factor) > rank(part.form_factor):
                issues.append(f"Motherboard ({mb.form_factor}) won't fit in this case ({part.form_factor})")

    return issues

@app.get("/api/components/types", status_code=status.HTTP_200_OK)
async def get_component_types():
    return ["CPU", "Motherboard", "GPU", "RAM", "Storage", "PSU", "Cooler", "Case", "OS", "Monitor"]


@app.get("/api/components/{component_id}", status_code=status.HTTP_200_OK)
async def get_component(component_id: int, db: db_dependency):
    component = db.query(models.Products).filter(models.Products.id == component_id).first()
    if component is None:
        raise HTTPException(status_code=404, detail="Component not found")
    return component


@app.get("/api/components/{component_id}/prices", status_code=status.HTTP_200_OK)
async def get_component_prices(component_id: int, db: db_dependency):
    component = db.query(models.Products).filter(models.Products.id == component_id).first()
    if component is None:
        raise HTTPException(status_code=404, detail="Component not found")
    return {"component_id": component_id, "price": component.price}


# ─── Build Management ─────────────────────────────────────────────────────────

@app.post("/api/builds/", status_code=status.HTTP_201_CREATED)
async def create_build(build: BuildBase, db: db_dependency):
    new_build = models.Build(
        name=build.name,
        user_id=build.user_id,
        total_price=build.total_price or Decimal("0"),
        total_wattage=build.total_wattage or Decimal("0"),
        shared_guid=build.shared_guid or str(0),
        created_at=build.created_at or datetime.utcnow()
    )
    db.add(new_build)
    db.commit()
    db.refresh(new_build)
    return new_build


@app.get("/api/users/{user_id}/active-build", status_code=status.HTTP_200_OK)
async def get_or_create_active_build(user_id: int, db: db_dependency):
    # Find the most recent build for this user with zero components
    empty_build = (
        db.query(models.Build)
        .filter(models.Build.user_id == user_id)
        .filter(
            ~db.query(models.BuildComponents)
            .filter(models.BuildComponents.build_id == models.Build.id)
            .exists()
        )
        .order_by(models.Build.created_at.desc())
        .first()
    )

    if empty_build:
        return empty_build

    # No empty build found — create a fresh one
    new_build = models.Build(
        user_id=user_id,
        name=f"Build {datetime.utcnow().strftime('%b %d, %H:%M')}",
        total_price=Decimal("0"),
        total_wattage=Decimal("0"),
        shared_guid=str(0),
        created_at=datetime.utcnow(),
    )
    db.add(new_build)
    db.commit()
    db.refresh(new_build)
    return new_build

@app.get("/api/users/{user_id}/builds", status_code=status.HTTP_200_OK)
async def get_user_builds(user_id: int, db: db_dependency):
    builds = db.query(models.Build).filter(models.Build.user_id == user_id).all()
    return builds

@app.get("/api/builds/{build_id}", status_code=status.HTTP_200_OK)
async def get_build(build_id: int, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    components = db.query(models.BuildComponents).filter(models.BuildComponents.build_id == build_id).all()
    return {"build": build, "components": components}


@app.put("/api/builds/{build_id}", status_code=status.HTTP_200_OK)
async def update_build(build_id: int, build: BuildBase, db: db_dependency):
    existing_build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if existing_build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    for key, value in build.dict().items():
        setattr(existing_build, key, value)
    db.commit()
    db.refresh(existing_build)
    return existing_build


@app.delete("/api/builds/{build_id}", status_code=status.HTTP_200_OK)
async def delete_build(build_id: int, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    db.query(models.BuildComponents).filter(models.BuildComponents.build_id == build_id).delete()
    db.delete(build)
    db.commit()
    return build


@app.post("/api/builds/{build_id}/components", status_code=status.HTTP_201_CREATED)
async def add_component_to_build(build_id: int, build_component: BuildComponentsBase, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")

    component = db.query(models.Products).filter(models.Products.id == build_component.component_id).first()
    if component is None:
        raise HTTPException(status_code=404, detail="Component not found")

    # Replace existing component of same type (swap logic)
    existing_entries = (
        db.query(models.BuildComponents)
        .join(models.Products, models.BuildComponents.component_id == models.Products.id)
        .filter(
            models.BuildComponents.build_id == build_id,
            models.Products.type == component.type
        )
        .all()
    )
    for old_entry in existing_entries:
        old_component = db.query(models.Products).filter(models.Products.id == old_entry.component_id).first()
        if old_component:
            build.total_price -= old_component.price * old_entry.quantity
            build.total_wattage -= (old_component.wattage or Decimal("0")) * old_entry.quantity
        db.delete(old_entry)

    # Add new entry
    new_entry = models.BuildComponents(**build_component.dict())
    db.add(new_entry)

    # Update totals
    build.total_price += component.price * build_component.quantity
    build.total_wattage += (component.wattage or Decimal("0")) * build_component.quantity

    db.commit()
    db.refresh(new_entry)
    return new_entry


@app.delete("/api/builds/{build_id}/components/{component_id}", status_code=status.HTTP_200_OK)
async def remove_component_from_build(build_id: int, component_id: int, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")

    entry = db.query(models.BuildComponents).filter(
        models.BuildComponents.build_id == build_id,
        models.BuildComponents.component_id == component_id
    ).first()
    if entry is None:
        raise HTTPException(status_code=404, detail="Component not found in build")

    component = db.query(models.Products).filter(models.Products.id == component_id).first()
    if component:
        build.total_price -= component.price * entry.quantity
        build.total_wattage -= (component.wattage or Decimal("0")) * entry.quantity

    db.delete(entry)
    db.commit()
    return entry


# ─── Compatibility & Validation ───────────────────────────────────────────────

@app.post("/api/builds/{build_id}/validate", status_code=status.HTTP_200_OK)
async def validate_build(build_id: int, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")

    # Load all components in this build with their full product data
    entries = db.query(models.BuildComponents).filter(models.BuildComponents.build_id == build_id).all()
    parts: dict[str, models.Products] = {}
    for entry in entries:
        product = db.query(models.Products).filter(models.Products.id == entry.component_id).first()
        if product:
            parts[product.type.lower()] = product

    warnings = []

    cpu = parts.get("cpu")
    motherboard = parts.get("motherboard")
    ram = parts.get("ram")
    case = parts.get("case")
    psu = parts.get("psu")
    cooler = parts.get("cooler")
    gpu = parts.get("gpu")

    # ── CPU ↔ Motherboard socket ──────────────────────────────────────────────
    if cpu and motherboard:
        if cpu.socket and motherboard.socket:
            if cpu.socket.strip().lower() != motherboard.socket.strip().lower():
                warnings.append({
                    "type": "socket_mismatch",
                    "severity": "error",
                    "message": f"CPU socket '{cpu.socket}' does not match "
                               f"Motherboard socket '{motherboard.socket}'.",
                    "components": ["CPU", "Motherboard"],
                })

    # ── Motherboard ↔ RAM type ────────────────────────────────────────────────
    if motherboard and ram:
        if motherboard.ram_type and ram.ram_type:
            if motherboard.ram_type.strip().lower() != ram.ram_type.strip().lower():
                warnings.append({
                    "type": "ram_type_mismatch",
                    "severity": "error",
                    "message": f"Motherboard supports '{motherboard.ram_type}' but "
                               f"selected RAM is '{ram.ram_type}'.",
                    "components": ["Motherboard", "RAM"],
                })

    # ── Motherboard ↔ Case form factor ────────────────────────────────────────
    FORM_FACTOR_HIERARCHY = ["itx", "matx", "micro-atx", "atx", "e-atx"]

    def form_rank(ff: str) -> int:
        ff = ff.strip().lower().replace(" ", "")
        for i, name in enumerate(FORM_FACTOR_HIERARCHY):
            if name in ff:
                return i
        return -1

    if motherboard and case:
        if motherboard.form_factor and case.form_factor:
            mb_rank = form_rank(motherboard.form_factor)
            case_rank = form_rank(case.form_factor)
            if mb_rank != -1 and case_rank != -1 and mb_rank > case_rank:
                warnings.append({
                    "type": "form_factor_mismatch",
                    "severity": "error",
                    "message": f"Motherboard form factor '{motherboard.form_factor}' "
                               f"is too large for Case '{case.form_factor}'.",
                    "components": ["Motherboard", "Case"],
                })

    # ── CPU Cooler ↔ CPU socket ───────────────────────────────────────────────
    if cooler and cpu:
        if cooler.socket and cpu.socket:
            # Cooler socket field may be comma-separated: "LGA1700,AM5,AM4"
            supported = [s.strip().lower() for s in cooler.socket.split(",")]
            if cpu.socket.strip().lower() not in supported:
                warnings.append({
                    "type": "cooler_socket_mismatch",
                    "severity": "warning",
                    "message": f"Cooler may not support CPU socket '{cpu.socket}'. "
                               f"Supported: {cooler.socket}.",
                    "components": ["Cooler", "CPU"],
                })

    # ── PSU wattage headroom ──────────────────────────────────────────────────
    if psu:
        psu_wattage = get_effective_wattage(psu)
        total_draw = sum(get_effective_wattage(p) for p in parts.values())
        if psu_wattage > 0 and total_draw > 0:
            headroom = psu_wattage - total_draw
            if headroom < 0:
                warnings.append({
                    "type": "psu_insufficient",
                    "severity": "error",
                    "message": f"PSU is {abs(headroom)}W underpowered. "
                               f"Components need ~{total_draw}W, PSU is {psu_wattage}W.",
                    "components": ["PSU"],
                })
            elif headroom < 100:
                warnings.append({
                    "type": "psu_tight",
                    "severity": "warning",
                    "message": f"PSU has only {headroom}W headroom ({total_draw}W draw, "
                               f"{psu_wattage}W PSU). Recommend 20% overhead.",
                    "components": ["PSU"],
                })

    # ── Motherboard RAM slots vs quantity ────────────────────────────────────
    if motherboard and ram:
        ram_entries = [e for e in entries
                       if parts.get(
                           db.query(models.Products)
                           .filter(models.Products.id == e.component_id)
                           .first().type.lower()
                       ) == ram]
        total_ram_sticks = sum(e.quantity for e in entries
                               if db.query(models.Products)
                               .filter(models.Products.id == e.component_id)
                               .first().type.lower() == "ram")
        if motherboard.ram_slots and total_ram_sticks > motherboard.ram_slots:
            warnings.append({
                "type": "ram_slots_exceeded",
                "severity": "error",
                "message": f"Build uses {total_ram_sticks} RAM sticks but "
                           f"Motherboard only has {motherboard.ram_slots} slots.",
                "components": ["Motherboard", "RAM"],
            })

    errors = [w for w in warnings if w["severity"] == "error"]
    return {
        "is_compatible": len(errors) == 0,
        "warnings": warnings,
    }

@app.post("/api/compatibility/check", status_code=status.HTTP_200_OK)
async def check_compatibility(component_id_1: int, component_id_2: int, db: db_dependency):
    c1 = db.query(models.Products).filter(models.Products.id == component_id_1).first()
    c2 = db.query(models.Products).filter(models.Products.id == component_id_2).first()
    if c1 is None or c2 is None:
        raise HTTPException(status_code=404, detail="One or both components not found")
    compatible = c1.socket == c2.socket if c1.socket and c2.socket else True
    return {"is_compatible": compatible, "component_1": c1, "component_2": c2}


# ─── Pricing ──────────────────────────────────────────────────────────────────

@app.post("/api/prices/refresh", status_code=status.HTTP_200_OK)
async def refresh_prices(build_id: int, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    return {"message": "Prices refreshed", "build_id": build_id}


# ─── Saved Builds & Sharing ───────────────────────────────────────────────────

@app.get("/api/users/me/builds", status_code=status.HTTP_200_OK)
async def get_user_builds(user_id: int, db: db_dependency):
    builds = db.query(models.Build).filter(models.Build.user_id == user_id).all()
    return builds


@app.post("/api/builds/{build_id}/share", status_code=status.HTTP_200_OK)
async def share_build(build_id: int, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.id == build_id).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    return {"shared_url": f"/api/builds/shared/{build.shared_guid}"}


@app.get("/api/builds/shared/{shared_guid}", status_code=status.HTTP_200_OK)
async def get_shared_build(shared_guid: str, db: db_dependency):
    build = db.query(models.Build).filter(models.Build.shared_guid == shared_guid).first()
    if build is None:
        raise HTTPException(status_code=404, detail="Shared build not found")
    components = db.query(models.BuildComponents).filter(models.BuildComponents.build_id == build.id).all()
    return {"build": build, "components": components}


# ─── Admin ────────────────────────────────────────────────────────────────────
@app.post("/api/components/", status_code=status.HTTP_201_CREATED)
async def create_component(product: ProductsBase, db: db_dependency):
    existing = db.query(models.Products).filter(
        func.lower(models.Products.name) == product.name.lower()
    ).first()

    if existing:
        for key, value in product.dict(exclude_none=True).items():
            if value is not None:
                setattr(existing, key, value)
        existing.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(existing)
        return existing

    new_product = models.Products(**product.dict())
    db.add(new_product)
    db.commit()
    db.refresh(new_product)
    return new_product

@app.post("/api/admin/components", status_code=status.HTTP_201_CREATED)
async def admin_add_component(product: ProductsBase, db: db_dependency):
    new_product = models.Products(**product.dict())
    db.add(new_product)
    db.commit()
    db.refresh(new_product)
    return new_product


@app.put("/api/admin/components/{component_id}", status_code=status.HTTP_200_OK)
async def admin_update_component(component_id: int, product: ProductsBase, db: db_dependency):
    existing = db.query(models.Products).filter(models.Products.id == component_id).first()
    if existing is None:
        raise HTTPException(status_code=404, detail="Component not found")
    for key, value in product.dict().items():
        setattr(existing, key, value)
    db.commit()
    db.refresh(existing)
    return existing


@app.get("/api/admin/compatibility-rules", status_code=status.HTTP_200_OK)
async def get_compatibility_rules():
    return {"rules": []}



# ---------------------------------------------------------------------------------------------------------------------------------------
@app.post("/users/", status_code=status.HTTP_201_CREATED)
async def create_user(user: UserBase, db: db_dependency):
    new_user = models.User(**user.dict())
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return new_user

@app.get("/users/{user_id}", status_code=status.HTTP_200_OK)
async def read_user(user_id: int, db:db_dependency):
    user = db.query(models.User).filter(models.User.id).first()
    if user is None:
        raise HTTPException(status_code=404, detail='User not found')
    return user


@app.post("/products/", status_code=status.HTTP_201_CREATED)
async def create_product(product: ProductsBase, db: db_dependency):
    new_product = models.Products(**product.dict())
    db.add(new_product)
    db.commit()
    db.refresh(new_product)
    return new_product

@app.get("/products/{product_id}", status_code=status.HTTP_200_OK)
async def read_product(product_id: int, db:db_dependency):
    product = db.query(models.Products).filter(models.Products.id).first()
    if product is None:
        raise HTTPException(status_code=404, detail='product not found')
    return product

@app.delete("/products/{product_id}", status_code=status.HTTP_200_OK)
async def delete_product(product_id: int, db:db_dependency):
    product = db.query(models.Products).filter(models.Products.id).first()
    if product is None:
        raise HTTPException(status_code=404, detail='product not found')
    db.delete(product)
    db.commit()
    return product