from langchain_core.tools import StructuredTool

from app.models.emi import EMIRequest
from app.models.SearchRequest import SearchRequest
from app.repositories.postgres_vehicle_repository import (
    PostgresVehicleRepository,
)
from app.services.finance_service import FinanceService
from app.services.vehicle_service import VehicleService, VehicleId
from sqlalchemy.exc import SQLAlchemyError
from langchain_core.tools import ToolException


class AgentTools:

    def __init__(self):
        repository = PostgresVehicleRepository()

        self.vehicle_service = VehicleService(
            repository=repository
        )
        self.finance_service = FinanceService()

    def search_vehicles(
        self,
        request: SearchRequest,
    ) -> list[dict[str, object]]:
        """Search vehicles using the provided search criteria."""

        try:
            vehicles = self.vehicle_service.search(
                brand=request.brand,
                model=request.model,
                variant=request.variant,
                max_price=request.max_price,
                vehicle_type=request.vehicle_type,
                min_price=request.min_price,
                sort_order=request.sort_order,
            )
        except SQLAlchemyError as exc:
            raise ToolException("Inventory is temporarily unavailable.") from exc
        # StructuredTool can encode dictionaries as JSON; Pydantic objects
        # otherwise become Python repr strings that the dashboard cannot read.
        return [vehicle.model_dump(mode="json") for vehicle in vehicles]

    def get_vehicle_details(
        self,
        vehicle_id: VehicleId,
    ) -> dict[str, object] | str:
        """Get detailed information about a vehicle using its ID."""

        try:
            vehicle = self.vehicle_service.get_by_id(vehicle_id)
        except SQLAlchemyError as exc:
            raise ToolException("Inventory is temporarily unavailable.") from exc

        if vehicle is None:
            return "Vehicle not found."

        return vehicle.model_dump(mode="json")

    def calculate_emi(
        self,
        principal: float,
        annual_rate: float,
        months: int,
    ) -> dict[str, float]:
        """Calculate monthly EMI and total loan cost."""

        return self.finance_service.calculate_emi(
            principal=principal,
            annual_rate=annual_rate,
            months=months,
        ).model_dump()

    def get_tools(self):
        return [
            StructuredTool.from_function(
                handle_tool_error=True,
                func=self.search_vehicles,
                name="search_vehicles",
                description=(
                    "Search vehicles using brand, model, variant, "
                    "minimum/maximum price, and vehicle type. Returns an ordered "
                    "shortlist of up to three distinct models, or up to three "
                    "variants when model is specified. sort_order defaults to "
                    "price_asc; use price_desc only when requested."
                ),
            ),
            StructuredTool.from_function(
                handle_tool_error=True,
                func=self.get_vehicle_details,
                name="get_vehicle_details",
                description=(
                    "Get detailed information about "
                    "a vehicle using its ID."
                ),
            ),
            StructuredTool.from_function(
                handle_tool_error=True,
                func=self.calculate_emi,
                name="calculate_emi",
                args_schema=EMIRequest,
                handle_validation_error=lambda exc: f"Invalid EMI request: {exc}",
                description=(
                    "Calculate monthly EMI and total "
                    "loan cost."
                ),
            ),
        ]
