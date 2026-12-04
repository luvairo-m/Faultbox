"""Общие константы Faultbox."""

# Адрес локального сервера.
HOST = "127.0.0.1"
DEFAULT_PORT = 8080

# Пути HTTP-интерфейса управления.
CONTROL_PREFIX = "/__faultbox/"
HEALTH_PATH = f"{CONTROL_PREFIX}health"
RESET_PATH = f"{CONTROL_PREFIX}reset"
VERIFY_PATH = f"{CONTROL_PREFIX}verify"

# Изоляция групп тестов.
TEST_CASE_HEADER = "x-test-case-id"
