# Change request CR2: keep data across restarts

Restarting the service currently loses every booking. Store rooms and bookings in **SQLite** at the file path given by the `FG_DB_PATH` environment variable (create it if it doesn't exist). Use the standard library `sqlite3` module or any pure-Python package.

- Rooms and bookings, including cancelled occurrences, must survive a restart.
- `POST /_test/reset` must also clear the database.
- The test clock (`PUT /_test/clock`) does not need to survive a restart.

The API does not change.
