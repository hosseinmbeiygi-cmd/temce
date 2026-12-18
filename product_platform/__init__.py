"""Product platform primitives shared by API and domain services.

This package is intentionally storage-agnostic. Database and Redis adapters can
be added behind the protocols without making domain code depend on a billing
provider or a particular persistence engine.
"""

from product_platform.tenancy.context import TenantContext

__all__ = ["TenantContext"]
