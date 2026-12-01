-- 0001_core — ФАЗА 1
-- Корисници, улоги, дозволи, одговорности, сесии, поставки и Audit Trail.
-- Правилата за интегритет се спроведуваат во самата база, не само во кодот.

CREATE FUNCTION set_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END $$;

-- ------------------------------------------------------------------ корисници
CREATE TABLE users (
  id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email                text NOT NULL CHECK (email ~ '^[^@\s]+@[^@\s]+$'),
  full_name            text NOT NULL CHECK (length(btrim(full_name)) > 0),
  password_hash        text NOT NULL,
  is_active            boolean NOT NULL DEFAULT true,
  must_change_password boolean NOT NULL DEFAULT true,
  department           text,
  job_title            text,
  failed_logins        integer NOT NULL DEFAULT 0,
  locked_until         timestamptz,
  last_login_at        timestamptz,
  password_changed_at  timestamptz,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX users_email_uq ON users (lower(email));
CREATE TRIGGER users_updated_at BEFORE UPDATE ON users
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Корисниците никогаш не се бришат: историјата и Audit Trail мора да останат.
CREATE FUNCTION users_no_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Корисниците не се бришат; деактивирајте ја сметката.' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER users_no_delete BEFORE DELETE ON users
  FOR EACH ROW EXECUTE FUNCTION users_no_delete();

-- ------------------------------------------------------------------ улоги
CREATE TABLE roles (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  code        text NOT NULL UNIQUE,
  name        text NOT NULL,
  description text,
  is_system   boolean NOT NULL DEFAULT true,
  sort_order  integer NOT NULL DEFAULT 0
);

INSERT INTO roles (code, name, description, sort_order) VALUES
  ('administrator', 'Администратор',
   'Administrator. Целосен пристап, вклучително корисници, улоги и поставки.', 10),
  ('management', 'Менаџмент',
   'Management. Преглед на сè и одобрувања на ниво на раководство.', 20),
  ('quality_manager', 'Менаџер за квалитет и безбедност на храна',
   'Quality / Food Safety Manager. Стандарди, регистри, неусогласености и CAPA.', 30),
  ('document_controller', 'Контролор на документи',
   'Document Controller. Контролирани документи и Master Mapping.', 40),
  ('department_responsible', 'Одговорен за оддел',
   'Department Responsible. Записи и задачи за својот оддел.', 50),
  ('operator', 'Оператор / вработен',
   'Operator / Employee. Свои задачи и записи.', 60),
  ('auditor', 'Аудитор / само читање',
   'Auditor / Read-only User. Само читање и извоз.', 70);

CREATE TABLE user_roles (
  user_id    bigint NOT NULL REFERENCES users(id),
  role_id    bigint NOT NULL REFERENCES roles(id),
  granted_at timestamptz NOT NULL DEFAULT now(),
  granted_by bigint REFERENCES users(id),
  PRIMARY KEY (user_id, role_id)
);

-- Каталогот на модули се синхронизира од кодот (app/catalog.py) при старт.
CREATE TABLE app_modules (
  code         text PRIMARY KEY,
  name         text NOT NULL,
  phase        text NOT NULL,
  sort_order   integer NOT NULL,
  is_available boolean NOT NULL DEFAULT false
);

CREATE TABLE role_permissions (
  role_id     bigint NOT NULL REFERENCES roles(id),
  module_code text NOT NULL REFERENCES app_modules(code) ON UPDATE CASCADE,
  can_read    boolean NOT NULL DEFAULT false,
  can_create  boolean NOT NULL DEFAULT false,
  can_edit    boolean NOT NULL DEFAULT false,
  can_approve boolean NOT NULL DEFAULT false,
  can_archive boolean NOT NULL DEFAULT false,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (role_id, module_code)
);

-- Одговорностите не се бришат: се затвораат со valid_to.
CREATE TABLE responsibilities (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     bigint NOT NULL REFERENCES users(id),
  area        text NOT NULL CHECK (length(btrim(area)) > 0),
  standard    text CHECK (standard IN ('IFS', 'GLOBALGAP', 'BOTH')),
  description text,
  valid_from  date NOT NULL DEFAULT current_date,
  valid_to    date,
  created_at  timestamptz NOT NULL DEFAULT now(),
  created_by  bigint REFERENCES users(id),
  CHECK (valid_to IS NULL OR valid_to >= valid_from)
);
CREATE INDEX responsibilities_user_idx ON responsibilities (user_id);

-- ------------------------------------------------------------------ сесии
CREATE TABLE sessions (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  token_hash   bytea NOT NULL UNIQUE,
  user_id      bigint NOT NULL REFERENCES users(id),
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  ip           text,
  user_agent   text,
  revoked_at   timestamptz
);
CREATE INDEX sessions_user_idx ON sessions (user_id);

-- ------------------------------------------------------------------ поставки
CREATE TABLE settings (
  key        text PRIMARY KEY,
  value      jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by bigint REFERENCES users(id)
);

-- ------------------------------------------------------------------ Audit Trail
-- Само додавање. Секој ред носи SHA-256 хаш од претходниот (синџир), па
-- подоцнежна измена или бришење се открива со audit_log_verify().
CREATE SEQUENCE audit_chain_seq;

CREATE TABLE audit_log (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  chain_seq     bigint UNIQUE,
  occurred_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
  actor_user_id bigint REFERENCES users(id),
  actor_label   text,
  action        text NOT NULL,
  entity_type   text,
  entity_id     text,
  summary       text,
  before_data   jsonb,
  after_data    jsonb,
  ip            text,
  user_agent    text,
  request_id    text,
  prev_hash     bytea,
  hash          bytea NOT NULL
);
CREATE INDEX audit_log_occurred_idx ON audit_log (occurred_at DESC);
CREATE INDEX audit_log_entity_idx ON audit_log (entity_type, entity_id);
CREATE INDEX audit_log_actor_idx ON audit_log (actor_user_id);
CREATE INDEX audit_log_action_idx ON audit_log (action);

CREATE FUNCTION audit_log_row_digest(r audit_log, prev bytea) RETURNS bytea
LANGUAGE sql STABLE AS $$
  SELECT sha256(convert_to(
    coalesce(encode(prev, 'hex'), '') || '|' ||
    r.chain_seq::text || '|' ||
    to_char(r.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US') || '|' ||
    coalesce(r.actor_user_id::text, '') || '|' || coalesce(r.actor_label, '') || '|' ||
    r.action || '|' || coalesce(r.entity_type, '') || '|' || coalesce(r.entity_id, '') || '|' ||
    coalesce(r.summary, '') || '|' ||
    coalesce(r.before_data::text, '') || '|' || coalesce(r.after_data::text, '') || '|' ||
    coalesce(r.ip, '') || '|' || coalesce(r.user_agent, '') || '|' || coalesce(r.request_id, ''),
    'UTF8'))
$$;

CREATE FUNCTION audit_log_before_insert() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  prev bytea;
BEGIN
  -- Заклучувањето го одредува редоследот на синџирот, па паралелните
  -- трансакции не можат да го раздвојат синџирот.
  PERFORM pg_advisory_xact_lock(7274672);
  NEW.chain_seq := nextval('audit_chain_seq');
  NEW.occurred_at := clock_timestamp();
  SELECT a.hash INTO prev
    FROM audit_log a
   WHERE a.chain_seq IS NOT NULL
   ORDER BY a.chain_seq DESC
   LIMIT 1;
  NEW.prev_hash := prev;
  NEW.hash := audit_log_row_digest(NEW, prev);
  RETURN NEW;
END $$;
CREATE TRIGGER audit_log_chain BEFORE INSERT ON audit_log
  FOR EACH ROW EXECUTE FUNCTION audit_log_before_insert();

CREATE FUNCTION audit_log_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Audit Trail е само за додавање: % не е дозволено.', TG_OP USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION audit_log_immutable();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION audit_log_immutable();

CREATE FUNCTION audit_log_verify()
RETURNS TABLE (ok boolean, checked bigint, first_bad_id bigint, last_hash text, message text)
LANGUAGE plpgsql STABLE AS $$
DECLARE
  r    audit_log;
  prev bytea := NULL;
  n    bigint := 0;
BEGIN
  FOR r IN SELECT * FROM audit_log ORDER BY chain_seq LOOP
    n := n + 1;
    IF r.prev_hash IS DISTINCT FROM prev THEN
      RETURN QUERY SELECT false, n, r.id, encode(prev, 'hex'),
        'Синџирот е прекинат: записот не покажува кон претходниот.'::text;
      RETURN;
    END IF;
    IF r.hash IS DISTINCT FROM audit_log_row_digest(r, prev) THEN
      RETURN QUERY SELECT false, n, r.id, encode(prev, 'hex'),
        'Содржината на записот е изменета: хашот не одговара.'::text;
      RETURN;
    END IF;
    prev := r.hash;
  END LOOP;
  RETURN QUERY SELECT true, n, NULL::bigint, encode(prev, 'hex'), 'Синџирот е целосен.'::text;
END $$;
