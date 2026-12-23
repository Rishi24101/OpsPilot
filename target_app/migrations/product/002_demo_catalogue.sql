INSERT INTO products (sku, name, price_cents, available) VALUES
    ('keyboard', 'Compact Keyboard', 4900, 50000),
    ('mouse', 'Wireless Mouse', 2500, 50000),
    ('monitor', 'Desk Monitor', 17900, 50000),
    ('headphones', 'Studio Headphones', 6900, 50000)
ON CONFLICT (sku) DO NOTHING;
