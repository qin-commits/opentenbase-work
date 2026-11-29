"""Catalog plugins shipped with this skill. Registration is explicit at installation time."""
from . import lock_waits, privilege_explain, table_info, table_placement

CATALOG_PLUGINS = {"table-info": table_info, "table-placement": table_placement,
                   "privilege-explain": privilege_explain, "lock-waits": lock_waits}
