ROLES: dict[str, str] = {
    "admin": "Администратор заказчика",
    "analyst": "Аналитик",
    "business": "Бизнес-пользователь",
    "support": "Администратор PrivateBI",
}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "admin": {
        "manage_users", "manage_sources", "manage_llm", "manage_settings",
        "manage_knowledge", "import_datasets", "ask", "edit_sql", "view_audit",
    },
    "analyst": {"manage_knowledge", "import_datasets", "ask", "edit_sql"},
    "business": {"ask"},
    "support": {"view_audit", "view_system"},
}


def permissions_for(roles: list[str], *, business_can_edit_sql: bool = True) -> set[str]:
    perms: set[str] = set()
    for role in roles:
        perms |= ROLE_PERMISSIONS.get(role, set())
    if "business" in roles and business_can_edit_sql:
        perms.add("edit_sql")
    return perms
