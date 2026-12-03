-- Exactly-once audit after a load / fault run (NFR-2). Every count must be 0.
SELECT 'bookings charged more than once' AS check_name, count(*) AS violations FROM (
  SELECT booking_id FROM payments WHERE kind = 'CHARGE' AND status = 'SUCCEEDED'
  GROUP BY booking_id HAVING count(*) > 1) x
UNION ALL
SELECT 'confirmed bookings without a succeeded charge', count(*) FROM bookings b
  WHERE b.status = 'CONFIRMED' AND NOT EXISTS (
    SELECT 1 FROM payments p WHERE p.booking_id = b.id AND p.kind = 'CHARGE'
      AND p.status = 'SUCCEEDED')
UNION ALL
SELECT 'succeeded charges on unconfirmed bookings without a refund', count(*) FROM payments p
  JOIN bookings b ON b.id = p.booking_id
  WHERE p.kind = 'CHARGE' AND p.status = 'SUCCEEDED' AND b.status <> 'CONFIRMED'
    AND NOT EXISTS (SELECT 1 FROM payments r WHERE r.booking_id = p.booking_id
                    AND r.kind = 'REFUND')
UNION ALL
SELECT 'overlapping active tickets', count(*) FROM tickets a JOIN tickets b
  ON a.trip_id = b.trip_id AND a.seat_id = b.seat_id AND a.id < b.id
  AND a.from_idx < b.to_idx AND b.from_idx < a.to_idx
  WHERE a.status IN ('HELD', 'CONFIRMED') AND b.status IN ('HELD', 'CONFIRMED');
