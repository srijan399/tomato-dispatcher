-- migrate:up
-- PostgreSQL delivers these refresh hints on commit and folds duplicates
-- for the same order within a transaction.
CREATE FUNCTION notify_order_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME = 'rider_locations' THEN
        -- The listener resolves active assignments after the ping commits.
        PERFORM pg_notify('rider_changes', NEW.rider_id::text);
    ELSE
        PERFORM pg_notify('order_changes', NEW.order_id::text);
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER tracking_status AFTER INSERT ON order_status_history
    FOR EACH ROW EXECUTE FUNCTION notify_order_change();

CREATE TRIGGER tracking_assignment AFTER INSERT OR UPDATE OF released_at ON assignments
    FOR EACH ROW EXECUTE FUNCTION notify_order_change();

CREATE TRIGGER tracking_location AFTER INSERT OR UPDATE ON rider_locations
    FOR EACH ROW EXECUTE FUNCTION notify_order_change();

-- migrate:down
DROP TRIGGER tracking_location ON rider_locations;
DROP TRIGGER tracking_assignment ON assignments;
DROP TRIGGER tracking_status ON order_status_history;
DROP FUNCTION notify_order_change();
