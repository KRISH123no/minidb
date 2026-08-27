-- A tour of what the engine supports. Run it with:
--   minidb ./shop.db -f examples/demo.sql

CREATE TABLE users  (id INT, name TEXT, city TEXT, score FLOAT);
CREATE TABLE orders (id INT, user_id INT, total FLOAT);

INSERT INTO users VALUES
    (1, 'ada',   'delhi',    9.5),
    (2, 'lin',   'guwahati', 7.0),
    (3, 'raj',   'delhi',    NULL),
    (4, 'meera', 'pune',     6.0);

INSERT INTO orders VALUES
    (10, 1, 250.0), (11, 1, 100.0), (12, 2, 75.5), (13, 3, 20.0), (14, 4, 310.0);

CREATE INDEX idx_users_id ON users (id);

-- Aggregation over a join.
SELECT u.city, COUNT(*) AS orders, SUM(o.total) AS revenue
FROM users u JOIN orders o ON u.id = o.user_id
GROUP BY u.city
HAVING SUM(o.total) > 50
ORDER BY revenue DESC;

-- The planner turns the equality on an indexed column into an IndexScan
-- and keeps the rest of the WHERE clause as a residual filter.
EXPLAIN SELECT name FROM users WHERE id = 2 AND score > 1;

-- NULL is unknown, not zero: raj is counted by COUNT(*) but not by AVG.
SELECT city, COUNT(*) AS people, AVG(score) AS avg_score
FROM users GROUP BY city ORDER BY city;
