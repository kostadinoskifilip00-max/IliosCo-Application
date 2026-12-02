-- ФАЗА 8: цели за KPI по стандард и година (одговор 10) и потврда на методологијата (одговор 8).
-- Само за додавање: нова цел или нова потврда е нов ред; важи последниот.
CREATE TABLE kpi_targets (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  code       text NOT NULL,
  standard   text NOT NULL CHECK (standard IN ('ifs', 'globalgap')),
  year       integer NOT NULL CHECK (year BETWEEN 2000 AND 2100),
  target     numeric NOT NULL,
  direction  text NOT NULL CHECK (direction IN ('min', 'max')),
  set_by     bigint NOT NULL REFERENCES users(id),
  set_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX kpi_targets_idx ON kpi_targets (standard, year, code, id DESC);

-- Потврдата важи за точно тој текст на методологијата (SHA-256); ако текстот се смени, треба нова потврда.
CREATE TABLE kpi_confirmations (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  code          text NOT NULL,
  method_sha256 text NOT NULL,
  confirmed_by  bigint NOT NULL REFERENCES users(id),
  confirmed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION kpi_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Целите и потврдите за KPI не се менуваат ни бришат; внесете нов запис.' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER kpi_targets_guard BEFORE UPDATE OR DELETE ON kpi_targets FOR EACH ROW EXECUTE FUNCTION kpi_append_only();
CREATE TRIGGER kpi_targets_no_truncate BEFORE TRUNCATE ON kpi_targets FOR EACH STATEMENT EXECUTE FUNCTION kpi_append_only();
CREATE TRIGGER kpi_confirmations_guard BEFORE UPDATE OR DELETE ON kpi_confirmations
  FOR EACH ROW EXECUTE FUNCTION kpi_append_only();
CREATE TRIGGER kpi_confirmations_no_truncate BEFORE TRUNCATE ON kpi_confirmations
  FOR EACH STATEMENT EXECUTE FUNCTION kpi_append_only();
