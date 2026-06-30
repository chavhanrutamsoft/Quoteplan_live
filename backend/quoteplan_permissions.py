"""QuotePlan Auth `userPermDetails` string constants (exact match from API)."""

# Project
PERM_CREATE_PROJECT = "create_project"
PERM_VIEW_PROJECT = "view_project"

# Customers (dropdown / BusinessEntity)
PERM_VIEW_CUSTOMER_SPA = "view_customer_spa"

# Purchase orders
PERM_VIEW_PO = "view_po"
PERM_VIEW_PO_PENDING_ITEMS = "view_po_pending_items"

# P&L / project_pnl
PERM_VIEW_PROJECT_PNL_REPORT = "view_project_p&l_report"
PERM_SHOW_P_AND_L = "show_p_and_l"

# User-facing denial (chat + REST detail in dev)
PERMISSION_DENIED_USER_MESSAGE = (
    "You don't have permission for this action in QuotePlan. "
    "Ask your administrator to grant the required permission."
)

PERMISSION_DENIED_VIEW_PROJECT = (
    "You don't have permission to view projects in QuotePlan. "
    "Ask your administrator to grant view project access."
)

PERMISSION_DENIED_PO = (
    "You don't have permission to view purchase orders in QuotePlan. "
    "Ask your administrator to grant the required PO permission."
)

PERMISSION_DENIED_PNL = (
    "You don't have permission to view project P&L in QuotePlan. "
    "Ask your administrator to grant the required report permission."
)

PERMISSION_DENIED_CUSTOMERS = (
    "You don't have permission to view customers in QuotePlan. "
    "Ask your administrator to grant customer view permission."
)

PERMISSION_DENIED_CREATE_PROJECT = (
    "You don't have permission to create projects in QuotePlan. "
    "Ask your administrator to grant create project permission."
)
