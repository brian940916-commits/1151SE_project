ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_status_check;
ALTER TABLE bookings ADD CONSTRAINT bookings_status_check
    CHECK (status IN ('pending','approved','rejected','checked_out','returned','expired','cancelled'));
ALTER TABLE booking_items DROP CONSTRAINT IF EXISTS booking_items_status_check;
ALTER TABLE booking_items ADD CONSTRAINT booking_items_status_check
    CHECK (status IN ('reserved','checked_out','returned','released'));

ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancelled_at timestamptz;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS legacy_duplicate boolean NOT NULL DEFAULT false;

-- Preserve existing requests and their item lists for manual review.
WITH ranked AS (
    SELECT booking_id, row_number() OVER (
        PARTITION BY user_id, room_id, booking_date, start_time, end_time
        ORDER BY legacy_duplicate, booking_id
    ) AS position
    FROM bookings WHERE status = 'pending'
)
UPDATE bookings b SET legacy_duplicate = true
FROM ranked r WHERE b.booking_id = r.booking_id AND r.position > 1;

CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_booking_slot
    ON bookings (user_id, room_id, booking_date, start_time, end_time)
    WHERE status = 'pending' AND NOT legacy_duplicate;
