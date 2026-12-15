"""Member 4 explicit connection prototype; NOT installed by create_app.

The event source, migration and wire contract still require members 1/2 review.
Importing this module creates no ORM metadata, route, event or database table.
"""


def install_review_connection(app, *, current_event, find_event, server_utc, writes=False):
    """Explicit review harness only. All three same-TX owner callbacks required.

    current_event(db, TaskDeadlineFact) -> DeadlineEvent or None (unknown)
    find_event(db, event_id) -> DeadlineEvent or None (absent)
    server_utc(db) -> aware UTC datetime, captured inside the caller's TX
    No callback may commit, use another DB session, or perform network IO.
    This does not approve the proposed HTTP/DDL/old-event access contract.
    """
    if app._got_first_request or "deadline_review_connection" in app.extensions:
        raise RuntimeError("Install exactly once during explicit application setup")
    if app.extensions["db_engine"].dialect.name != "mysql":
        raise RuntimeError("Deadline confirmation review requires MySQL")
    if (not all(callable(c) for c in (current_event, find_event, server_utc))
            or type(writes) is not bool or app.config.get("ENABLE_COMMON_WRITE_DRAFT") is not True):
        raise ValueError("Explicit same-TX event/clock callbacks and common W1 support required")
    from . import connection as port
    from ...write_requests import register_write_action, register_write_result_reader
    app.extensions["deadline_review_connection"] = (current_event, find_event, server_utc, writes)
    register_write_result_reader(app, action=port.ACTION, authorize=port.authorize_result, read_only=not writes)
    if writes:
        register_write_action(app, action=port.ACTION, authorize=port.authorize_result,
                              result_fields={"event_id", "confirmed_at"})
        app.register_blueprint(port.bp)
