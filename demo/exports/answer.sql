-- PrivateBI Agent: фактически выполненный SQL
-- Источник: Демо-продажи (PostgreSQL)
-- Время выполнения: 2026-12-17T17:47:36.036103+00:00
-- Модель: qwen2.5-coder:7b
-- SQL: отредактирован пользователем
-- Результат: строк 4; выборка полная

SELECT * FROM (
SELECT region, count(*) AS orders_cnt FROM sales.customers GROUP BY region ORDER BY orders_cnt DESC
) AS _pbi_q LIMIT 10001;
