from fastapi import APIRouter

from app.api.v1 import account, auth, checkout, public
from app.api.v1.admin import products as admin_products
from app.api.v1.admin import reviews as admin_reviews
from app.api.v1.admin import routes as admin

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(public.router, tags=["public"])
api_router.include_router(auth.router, tags=["customer auth"])
api_router.include_router(account.router, tags=["account"])
api_router.include_router(checkout.router, tags=["checkout"])
api_router.include_router(admin.router, tags=["admin"])
api_router.include_router(admin_products.router, tags=["admin products"])
api_router.include_router(admin_reviews.router, tags=["admin reviews"])
