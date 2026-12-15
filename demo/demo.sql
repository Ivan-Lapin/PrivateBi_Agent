DROP SCHEMA IF EXISTS sales CASCADE;
CREATE SCHEMA sales;

CREATE TABLE sales.customers (
    customer_id serial PRIMARY KEY,
    full_name text NOT NULL,
    region text NOT NULL
);
CREATE TABLE sales.products (
    product_id serial PRIMARY KEY,
    product_name text NOT NULL,
    category text NOT NULL,
    price numeric(12,2) NOT NULL
);
CREATE TABLE sales.orders (
    order_id bigserial PRIMARY KEY,
    customer_id int NOT NULL REFERENCES sales.customers(customer_id),
    product_id int NOT NULL REFERENCES sales.products(product_id),
    quantity int NOT NULL,
    amount numeric(12,2) NOT NULL,
    order_date date NOT NULL
);
CREATE VIEW sales.v_monthly_revenue AS
SELECT date_trunc('month', order_date)::date AS month, sum(amount) AS revenue
FROM sales.orders GROUP BY 1;

INSERT INTO sales.customers (full_name, region) VALUES
 ('ООО Ромашка', 'Москва'), ('ИП Иванов', 'Санкт-Петербург'), ('ООО Вектор', 'Казань'),
 ('ЗАО Заря', 'Москва'), ('ООО Север', 'Новосибирск');
INSERT INTO sales.products (product_name, category, price) VALUES
 ('Ноутбук', 'Электроника', 65000), ('Мышь', 'Электроника', 1500),
 ('Кресло', 'Мебель', 12000), ('Стол', 'Мебель', 20000), ('Принтер', 'Электроника', 15000);
INSERT INTO sales.orders (customer_id, product_id, quantity, amount, order_date)
SELECT 1 + (g % 5), 1 + (g % 5), 1 + (g % 3), 2000 + (g * 137) % 50000,
       DATE '2025-01-01' + (g % 330)
FROM generate_series(1, 200) AS g;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bi_reader') THEN
    CREATE ROLE bi_reader LOGIN PASSWORD 'bi_reader_pass';
  END IF;
END $$;
GRANT CONNECT ON DATABASE demo TO bi_reader;
GRANT USAGE ON SCHEMA sales TO bi_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA sales TO bi_reader;
