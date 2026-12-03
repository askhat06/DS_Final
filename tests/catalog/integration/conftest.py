# Reuse the booking-core integration setup (real PostgreSQL, migrations, TRUNCATE per
# test, ASGI client, World fixture) instead of a second copy of it.
from tests.booking.integration.conftest import clean_db, client, migrated  # noqa: F401
from tests.booking.integration.helpers import world  # noqa: F401
