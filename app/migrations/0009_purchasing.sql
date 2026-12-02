-- ФАЗА 5А: набавки, прием и добавувачи без миграција на регистрите (одлука на ревизорот, 02.12.2026).
-- Набавките (I1), приемот (I2) и добавувачите (I3) остануваат во Drive; апликацијата ги чита преку Фаза 3.
-- Тука се чуваат само: алијаси на имиња на добавувачи (потврдени од човек) и картички на формулари (точка 16).

CREATE TABLE supplier_aliases (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  alias       text NOT NULL CHECK (btrim(alias) <> ''),
  alias_key   text NOT NULL UNIQUE,                 -- нормализирано име, како што се пишува во I1/I2
  supplier    text NOT NULL CHECK (btrim(supplier) <> ''),   -- името на добавувачот во I3
  created_by  bigint REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE form_cards (
  id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id           bigint NOT NULL UNIQUE REFERENCES documents(id),
  filled_by             text,
  approved_by           text,
  required_fields       text,
  register_id           bigint REFERENCES registers(id),
  governing_document_id bigint REFERENCES documents(id),
  evidence              text,
  kpis                  text,
  updated_by            bigint REFERENCES users(id),
  updated_at            timestamptz NOT NULL DEFAULT now()
);

-- Картичките се менуваат (со Audit Trail), но не се бришат.
CREATE FUNCTION form_cards_no_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Картичката на формуларот не се брише.' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER form_cards_no_delete BEFORE DELETE OR TRUNCATE ON form_cards
  FOR EACH STATEMENT EXECUTE FUNCTION form_cards_no_delete();
