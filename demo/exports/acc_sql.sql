-- PrivateBI Agent: фактически выполненный SQL
-- Источник: Демо-продажи (PostgreSQL)
-- Время выполнения: 2026-12-17T21:25:07.448194+00:00
-- Модель: qwen2.5-coder:7b
-- SQL: отредактирован пользователем
-- Результат: строк 4; выборка полная

SELECT * FROM (
SELECT region, count(*) AS customers_cnt FROM sales.customers GROUP BY region ORDER BY customers_cnt DESC
) AS _pbi_q LIMIT 10001;
