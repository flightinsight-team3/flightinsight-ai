-- Status of one flight on one local departure date, e.g.
--   SELECT * FROM dbo.fn_flight_status('AA', '100', '2024-01-15');
-- Returns one row per leg (a flight number can fly several legs a day); no rows = no such flight
-- in the loaded months. Delay causes are only reported by BTS for arrivals 15+ minutes late.
CREATE FUNCTION dbo.fn_flight_status (
    @carrier_code  VARCHAR(3),
    @flight_number VARCHAR(10),
    @flight_date   DATE
)
RETURNS TABLE
AS
RETURN
SELECT f.flight_id,
       f.full_date,
       f.carrier_code,
       f.airline_name,
       f.flight_number,
       f.origin,
       f.origin_city,
       f.dest,
       f.dest_city,
       f.sched_dep_local,
       f.sched_dep_utc,
       f.actual_dep_utc,
       f.sched_arr_utc,
       f.actual_arr_utc,
       f.dep_delay_min,
       f.arr_delay_min,
       CASE
           WHEN f.is_cancelled = 1 THEN 'Cancelled'
           WHEN f.is_diverted = 1 THEN 'Diverted'
           WHEN f.is_on_time = 1 THEN 'On time'
           WHEN f.is_completed = 1 THEN 'Delayed'
           ELSE 'Unknown'
       END AS status,
       f.cancellation_reason,
       c.carrier_delay_min,
       c.weather_delay_min,
       c.nas_delay_min,
       c.security_delay_min,
       c.late_aircraft_delay_min,
       f.origin_temperature_f,
       f.origin_wind_speed_mph,
       f.origin_visibility_mi,
       f.origin_present_weather,
       f.dest_temperature_f,
       f.dest_wind_speed_mph,
       f.dest_visibility_mi,
       f.dest_present_weather
FROM dbo.vw_flights AS f
OUTER APPLY (
    SELECT SUM(CASE WHEN dc.cause_code = 'carrier' THEN dc.delay_minutes END) AS carrier_delay_min,
           SUM(CASE WHEN dc.cause_code = 'weather' THEN dc.delay_minutes END) AS weather_delay_min,
           SUM(CASE WHEN dc.cause_code = 'nas' THEN dc.delay_minutes END) AS nas_delay_min,
           SUM(CASE WHEN dc.cause_code = 'security' THEN dc.delay_minutes END) AS security_delay_min,
           SUM(CASE WHEN dc.cause_code = 'late_aircraft' THEN dc.delay_minutes END)
               AS late_aircraft_delay_min
    FROM dbo.fact_flight_delay_causes AS dc
    WHERE dc.flight_id = f.flight_id
) AS c
WHERE f.carrier_code = UPPER(@carrier_code)
  AND f.flight_number = @flight_number
  AND f.date_key = YEAR(@flight_date) * 10000 + MONTH(@flight_date) * 100 + DAY(@flight_date);
