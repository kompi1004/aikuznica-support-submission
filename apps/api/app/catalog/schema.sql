CREATE SCHEMA IF NOT EXISTS support_data;

CREATE TABLE IF NOT EXISTS support_data.catalog_snapshots (
    snapshot_id text PRIMARY KEY,
    snapshot_date text NOT NULL,
    offer_count integer NOT NULL DEFAULT 0 CHECK (offer_count >= 0)
);

CREATE TABLE IF NOT EXISTS support_data.active_catalog (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    snapshot_id text NOT NULL REFERENCES support_data.catalog_snapshots(snapshot_id)
);

CREATE TABLE IF NOT EXISTS support_data.offers (
    snapshot_id text NOT NULL REFERENCES support_data.catalog_snapshots(snapshot_id) ON DELETE CASCADE,
    position integer NOT NULL,
    offer_id text NOT NULL,
    group_id text,
    group_name text,
    name text NOT NULL,
    vendor text,
    vendor_code text,
    description text,
    url text,
    price text,
    currency text,
    availability boolean,
    params jsonb NOT NULL,
    category_path text[] NOT NULL,
    raw jsonb NOT NULL,
    document tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('russian', coalesce(group_name, '') || ' ' || name), 'A')
        || setweight(to_tsvector('russian', coalesce(vendor, '') || ' ' || coalesce(vendor_code, '')), 'B')
        || setweight(to_tsvector('russian', coalesce(description, '') || ' ' || category_text), 'C')
    ) STORED,
    category_text text NOT NULL,
    PRIMARY KEY (snapshot_id, offer_id)
);

CREATE INDEX IF NOT EXISTS support_offer_group ON support_data.offers (snapshot_id, group_id, position);
CREATE INDEX IF NOT EXISTS support_offer_vendor_code ON support_data.offers (snapshot_id, lower(vendor_code));
CREATE INDEX IF NOT EXISTS support_offer_exact_name ON support_data.offers (snapshot_id, lower(coalesce(group_name, name)));
CREATE INDEX IF NOT EXISTS support_offer_document ON support_data.offers USING GIN (document);

CREATE TABLE IF NOT EXISTS support_data.knowledge (
    source_id text PRIMARY KEY,
    service text NOT NULL,
    group_ids text[] NOT NULL,
    title text NOT NULL,
    text text NOT NULL,
    payload jsonb NOT NULL,
    document tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('russian', title), 'A')
        || setweight(to_tsvector('russian', text), 'B')
    ) STORED
);

CREATE INDEX IF NOT EXISTS support_knowledge_document ON support_data.knowledge USING GIN (document);
