from app.repositories.postgres_vehicle_repository import (
    PostgresVehicleRepository,
)
from app.services.vehicle_service import VehicleService


def create_service():
    repository = PostgresVehicleRepository()

    return VehicleService(
        repository=repository
    )


def test_search_by_brand_and_price():
    service = create_service()

    results = service.search(
        brand="Honda",
        max_price=1000000,
    )

    assert len(results) == 1

    assert {vehicle.model for vehicle in results} == {"Amaze"}
    assert results[0].variant == "V"


def test_search_shortlist_and_price_order():
    service = create_service()
    for order in ("price_asc", "price_desc"):
        results = service.search(sort_order=order)
        assert len(results) == 3
        assert len({(v.brand.lower(), v.model.lower()) for v in results}) == 3
        assert [v.price for v in results] == sorted(
            (v.price for v in results), reverse=order == "price_desc"
        )


def test_search_model_variants_and_inclusive_range():
    service = create_service()
    results = service.search(
        brand="honda", model="amaze", min_price=757700, max_price=884800
    )
    assert [v.price for v in results] == [757700, 867700, 884800]
    assert [v.price for v in service.search(
        brand="Honda", model="Amaze", min_price=757700, max_price=884800,
        sort_order="price_desc",
    )] == [884800, 867700, 757700]


def test_get_vehicle_by_id():
    service = create_service()

    vehicle = service.get_by_id(1)

    assert vehicle is not None
    assert vehicle.model == "Alto K10"
    assert vehicle.variant == "LXi"
    assert vehicle.brand == "Maruti Suzuki"


def test_get_missing_vehicle():
    service = create_service()

    vehicle = service.get_by_id(999)

    assert vehicle is None

def test_separate_variant_search_and_details():
    """Keep trims separate and combine model/variant filters without case sensitivity."""
    service = create_service()
    results = service.search(brand="honda", model="amaze", variant="vx")
    assert [vehicle.id for vehicle in results] == [413, 414]
    assert all(vehicle.model == "Amaze" for vehicle in results)
    assert all(vehicle.variant == "VX" for vehicle in results)
    assert service.get_by_id(413).model_dump()["variant"] == "VX"
    assert service.search(model="Amaze", variant="missing") == []


def test_missing_variant_is_optional():
    from app.models.vehicle import Vehicle

    vehicle = Vehicle(id=1, model="City", brand="Honda", price=1000000, vehicle_type="Sedan")
    assert vehicle.variant is None
