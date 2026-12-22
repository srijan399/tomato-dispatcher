from fastapi import FastAPI

app = FastAPI()  # Application instance


# health endpoint
@app.get("/")
async def root():
    return {"message": "API running"}
