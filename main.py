import ee
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from datetime import datetime, timedelta

# Initialize Earth Engine
ee.Initialize(project="possible-aspect-471008-f4")

app = FastAPI(
    title="Blue Carbon and Air Quality API",
    description="Blue Carbon API with 25-year carbon projection using NDVI trends."
)

# --- Input Models ---
class BlueCarbonInput(BaseModel):
    longitude: float
    latitude: float
    hectares: float
    start_date: str  # baseline start date
    end_date: str    # baseline end date

class COReadingInput(BaseModel):
    longitude: float
    latitude: float

class PredictSequestrationInput(BaseModel):
    longitude: float
    latitude: float
    hectares: float

# Helper: check coastal using Global Surface Water occurrence
def is_coastal_location(point: ee.Geometry.Point) -> bool:
    try:
        buffer_zone = point.buffer(1000)
        water_occurrence = ee.Image("JRC/GSW1_4/GlobalSurfaceWater").select("occurrence")
        water_stats = water_occurrence.reduceRegion(
            reducer=ee.Reducer.mean(),
            geometry=buffer_zone,
            scale=30
        ).get("occurrence").getInfo()
        return water_stats is not None and water_stats > 1
    except:
        return False

# NDVI Trend over historical years 
def compute_ndvi_trend(point, start_date, end_date):
    try:
        # Load Sentinel-2 SR imagery
        collection = ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED") \
            .filterDate(start_date, end_date) \
            .filterBounds(point) \
            .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 20)) \
            .map(lambda img: img.normalizedDifference(["B8", "B4"]).rename("NDVI"))

        # Compute median NDVI per year
        years = ee.List.sequence(int(start_date[:4]), int(end_date[:4]))
        yearly_ndvi = years.map(lambda y:
            collection.filter(ee.Filter.calendarRange(y, y, 'year')).median()
                    .reduceRegion(ee.Reducer.mean(), point, 10)
                    .get("NDVI")
        )

        yearly_ndvi_list = yearly_ndvi.getInfo()
        # Simple linear trend
        diffs = [yearly_ndvi_list[i+1]-yearly_ndvi_list[i] for i in range(len(yearly_ndvi_list)-1)]
        avg_trend = sum([d for d in diffs if d is not None]) / max(len(diffs),1)
        return avg_trend if avg_trend is not None else 0
    except:
        return 0


import ee
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from datetime import datetime, timedelta

# Initialize Earth Engine
ee.Initialize(project="possible-aspect-471008-f4")

app = FastAPI(title="Blue Carbon API", description="NDVI/NDWI and Blue Carbon calculation.")

class BlueCarbonInput(BaseModel):
    longitude: float
    latitude: float
    hectares: float

# Helper: check coastal
def is_coastal_location(point: ee.Geometry.Point) -> bool:
    try:
        buffer_zone = point.buffer(3000)  # 3 km ka buffer zone set hai
        water_occurrence = ee.Image("JRC/GSW1_4/GlobalSurfaceWater").select("occurrence")
        water_stats = water_occurrence.reduceRegion(
            reducer=ee.Reducer.mean(),
            geometry=buffer_zone,
            scale=30,
            bestEffort=True
        ).get("occurrence").getInfo()
        # Treat >1% occurrence as coastal
        return water_stats is not None and water_stats > 1
    except:
        return False
@app.post("/calculate_blue_carbon")
async def calculate_blue_carbon_indices(data: BlueCarbonInput):
    # Input validation
    if not (-180 <= data.longitude <= 180):
        raise HTTPException(status_code=400, detail="Longitude must be between -180 and 180")
    if not (-90 <= data.latitude <= 90):
        raise HTTPException(status_code=400, detail="Latitude must be between -90 and 90")
    if data.hectares <= 0:
        raise HTTPException(status_code=400, detail="Hectares must be greater than 0")

    point = ee.Geometry.Point([data.longitude, data.latitude])
    if not is_coastal_location(point):
        raise HTTPException(status_code=400, detail="Location is not coastal.")

    try:
        # Use last 6 months
        end_date = datetime.utcnow()
        start_date = end_date - timedelta(days=180)
        start_str = start_date.strftime("%Y-%m-%d")
        end_str = end_date.strftime("%Y-%m-%d")

        area_of_interest = point.buffer(1000)

        # Sentinel-2 collection
        collection = ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED") \
            .filterDate(start_str, end_str) \
            .filterBounds(area_of_interest) \
            .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 80))

        median_image = collection.median()

        # Agr Sentinel-2 imagery fallback -> Landsat 8 TOA load krna hai
        if not median_image.bandNames().getInfo():
            collection = ee.ImageCollection("LANDSAT/LC08/C01/T1_TOA") \
                .filterDate(start_str, end_str) \
                .filterBounds(area_of_interest) \
                .filter(ee.Filter.lt("CLOUD_COVER", 80))
            median_image = collection.median()
            if not median_image.bandNames().getInfo():
                raise HTTPException(status_code=404, detail="No imagery available for this location.")

            # NDVI/NDWI for Landsat 8
            ndvi = median_image.normalizedDifference(["B5", "B4"]).rename("NDVI")
            ndwi = median_image.normalizedDifference(["B3", "B5"]).rename("NDWI")
        else:
            # NDVI/NDWI for Sentinel-2
            ndvi = median_image.normalizedDifference(["B8", "B4"]).rename("NDVI")
            ndwi = median_image.normalizedDifference(["B3", "B8"]).rename("NDWI")

        # Compute mean over point
        ndvi_value = ndvi.reduceRegion(ee.Reducer.mean(), point, scale=10, bestEffort=True).get("NDVI").getInfo()
        ndwi_value = ndwi.reduceRegion(ee.Reducer.mean(), point, scale=10, bestEffort=True).get("NDWI").getInfo()

        # Mangrove Index
        mangrove_index = (ndvi_value - ndwi_value) if ndvi_value is not None and ndwi_value is not None else None

        # Convert NDVI/NDWI to int rating
        ndvi_int = int(ndvi_value * 100) if ndvi_value is not None else None
        ndwi_int = int(ndwi_value * 100) if ndwi_value is not None else None

        # Mangrove suitability message
        if mangrove_index is not None and mangrove_index > 0.3:
            message = "Warning: Healthy mangroves already exist here."
        else:
            message = "Suitable for mangrove planting."

        # Estimated blue carbon (25 Saal)
        sequestration_factor = 3082.8  # tCO2e/hectare
        estimated_sequestration = data.hectares * sequestration_factor

        return {
            "status": message,
            "longitude": data.longitude,
            "latitude": data.latitude,
            "hectares": data.hectares,
            "estimated_co2e_tonnes": round(estimated_sequestration, 2),
            "timeframe": "25 years",
            "mean_ndvi_int": ndvi_int,
            "mean_ndwi_int": ndwi_int,
            "mangrove_index": round(mangrove_index, 4) if mangrove_index is not None else None
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --- CO Reading Area ---
@app.post("/get_carbon_monoxide_reading")
async def get_carbon_monoxide_reading(data: COReadingInput):
    point = ee.Geometry.Point([data.longitude, data.latitude])
    end_date = datetime.utcnow()
    start_date = end_date - timedelta(days=30)

    try:
        co_collection = ee.ImageCollection("COPERNICUS/S5P/OFFL/L3_CO") \
            .filterDate(start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d")) \
            .filterBounds(point) \
            .select("CO_column_number_density")

        mean_co = co_collection.mean().reduceRegion(
            ee.Reducer.mean(), point, 1113.2
        ).get("CO_column_number_density").getInfo()

        if mean_co is None:
            raise HTTPException(status_code=404, detail="No CO data available for this location.")

        return {
            "longitude": data.longitude,
            "latitude": data.latitude,
            "mean_co_tonnes_per_sq_km": round(mean_co*28.01,4),
            "data_source": "Sentinel-5P (last 30 days)"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/predict_sequestration")
async def predict_sequestration(data: PredictSequestrationInput):
    point = ee.Geometry.Point([data.longitude, data.latitude])

    # Coastal Area check
    if not is_coastal_location(point):
        raise HTTPException(status_code=400, detail="Location is not coastal.")

    try:
        # Historical period: last 5 years
        end_date = datetime.utcnow()
        start_date = end_date.replace(year=end_date.year - 5)
        start_str = start_date.strftime("%Y-%m-%d")
        end_str = end_date.strftime("%Y-%m-%d")

        # Sentinel-2 collection
        collection = ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED") \
            .filterDate(start_str, end_str) \
            .filterBounds(point) \
            .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 20)) \
            .map(lambda img: img.addBands(
                img.normalizedDifference(["B8","B4"]).subtract(
                img.normalizedDifference(["B3","B8"])
                ).rename("MangroveIndex")
            ))

        # Compute median MangroveIndex
        median_image = collection.median()
        mangrove_index_value = median_image.reduceRegion(
            reducer=ee.Reducer.mean(),
            geometry=point,
            scale=10
        ).get("MangroveIndex").getInfo() or 0

        # Annual trend calculator
        yearly_values = []
        for y in range(5):
            year_start = start_date.replace(year=start_date.year + y)
            year_end = start_date.replace(year=start_date.year + y + 1)
            year_coll = collection.filterDate(year_start.strftime("%Y-%m-%d"),
                                             year_end.strftime("%Y-%m-%d"))
            year_med = year_coll.median().reduceRegion(
                ee.Reducer.mean(), point, 10
            ).get("MangroveIndex").getInfo()
            if year_med is not None:
                yearly_values.append(year_med)

        annual_change = 0
        if len(yearly_values) >= 2:
            diffs = [yearly_values[i+1]-yearly_values[i] for i in range(len(yearly_values)-1)]
            annual_change = sum(diffs)/len(diffs)

        # 25 yr prediction (5 yr intervals)
        projection = []
        current_value = mangrove_index_value
        for year in range(5, 26, 5):
            projection.append(round(current_value + annual_change*year, 4))

        return {
            "longitude": data.longitude,
            "latitude": data.latitude,
            "hectares": data.hectares,
            "current_mangrove_index": round(current_value, 4),
            "avg_annual_trend": round(annual_change, 5),
            "blue_carbon_projection_5_25_years": {
                "5_years": projection[0],
                "10_years": projection[1],
                "15_years": projection[2],
                "20_years": projection[3],
                "25_years": projection[4],
            },
            "note": "Projection based on last 5 years NDVI-NDWI trend."
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
