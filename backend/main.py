import os
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from routers import menu

# Local dev: pick up SUPABASE_URL / SUPABASE_PUBLISHABLE_KEY from the repo-root .env.
# On Vercel there is no .env and the project env vars are used.
load_dotenv()

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        os.getenv("FRONTEND_URL", "http://localhost:5173")
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(menu.router)

@app.get("/")
def root():
    return {"message": "Dining app API running"}