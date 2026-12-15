from fastapi import APIRouter

from app.api.v1 import account, auth, checkout, identity, public
from app.api.v1.admin import administration as admin_administration
from app.api.v1.admin import catalogue as admin_catalogue
from app.api.v1.admin import customers as admin_customers
from app.api.v1.admin import finance as admin_finance
from app.api.v1.admin import marketing as admin_marketing
from app.api.v1.admin import orders as admin_orders
from app.api.v1.admin import products as admin_products
from app.api.v1.admin import reviews as admin_reviews
from app.api.v1.admin import routes as admin

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(identity.router, tags=["Authentication"])
api_router.include_router(auth.router, tags=["Authentication"])
api_router.include_router(public.router, tags=["Storefront (public)"])
api_router.include_router(account.router, tags=["Customer account"])
api_router.include_router(checkout.router, tags=["Checkout"])
api_router.include_router(admin.router, tags=["Admin"])
api_router.include_router(admin_products.router, tags=["Admin products"])
api_router.include_router(admin_reviews.router, tags=["Admin reviews"])
api_router.include_router(admin_catalogue.router, tags=["Admin catalogue"])
api_router.include_router(admin_orders.router, tags=["Admin orders"])
api_router.include_router(admin_finance.router, tags=["Admin finance"])
api_router.include_router(admin_customers.router, tags=["Admin customers"])
api_router.include_router(admin_marketing.router, tags=["Admin marketing"])
api_router.include_router(admin_administration.router, tags=["Admin administration"])
