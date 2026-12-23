-- Run once as the database owner/superuser after creating the VKT application database.
-- Use a unique strong password and keep it only in the server's protected .env.
-- This role has no write, schema, sequence, customer, order, payment, CRM or try-on privileges.

CREATE ROLE vkt_chatbot_ro
    LOGIN PASSWORD 'REPLACE_WITH_A_LONG_RANDOM_SECRET'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;

SELECT format('GRANT CONNECT ON DATABASE %I TO vkt_chatbot_ro', current_database()) \\gexec
GRANT USAGE ON SCHEMA public TO vkt_chatbot_ro;

REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM vkt_chatbot_ro;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM vkt_chatbot_ro;

-- Only approved, non-sensitive catalogue columns.
GRANT SELECT (
    id, slug, name, category, description, price, sale_price,
    retail_price, wholesale_price, retail_min_order_qty, wholesale_min_order_qty,
    bulk_min_quantity, bulk_discount_type, bulk_discount_value,
    stock_quantity, is_active, is_new_arrival, created_at
) ON TABLE public.products TO vkt_chatbot_ro;

GRANT SELECT (
    id, product_id, variant_type, variant_value, stock_quantity, additional_price
) ON TABLE public.product_variants TO vkt_chatbot_ro;

-- Campaign fields used only to calculate and describe public offers.
GRANT SELECT (
    id, name, description, discount_type, discount_value, max_discount_amount,
    starts_at, ends_at, priority, status, apply_to_all, campaign_type,
    daily_start_time, daily_end_time, weekdays
) ON TABLE public.campaigns TO vkt_chatbot_ro;

GRANT SELECT (campaign_id, product_id)
    ON TABLE public.campaign_products TO vkt_chatbot_ro;
GRANT SELECT (campaign_id, category)
    ON TABLE public.campaign_categories TO vkt_chatbot_ro;

-- Explicitly deny all mutation privileges, even if broader grants are later added.
REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
    ON ALL TABLES IN SCHEMA public FROM vkt_chatbot_ro;

-- Verify role permissions. These must all be false:
-- SELECT has_table_privilege('vkt_chatbot_ro','public.orders','SELECT');
-- SELECT has_table_privilege('vkt_chatbot_ro','public.payments','SELECT');
-- SELECT has_table_privilege('vkt_chatbot_ro','public.customers','SELECT');
-- SELECT has_table_privilege('vkt_chatbot_ro','public.tryon_jobs','SELECT');
-- Verify the role cannot write:
-- SELECT has_table_privilege('vkt_chatbot_ro','public.products','UPDATE');
