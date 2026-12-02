-- ФАЗА 7: интерни проверки (план, чек-листа, наоди). Неусогласеностите и CAPA остануваат
-- во постојните Excel регистри (одлука на ревизорот); апликацијата ги само прикажува.
-- Ништо не се брише; завршена проверка, одобрена чек-листа и затворен наод не се менуваат.

-- Регистри што се прикажуваат во прегледот „Неусогласености и CAPA“.
ALTER TABLE registers ADD COLUMN capa_view boolean NOT NULL DEFAULT false;

CREATE TABLE audit_checklists (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name          text NOT NULL CHECK (btrim(name) <> ''),
  standard      text NOT NULL CHECK (standard IN ('ifs', 'globalgap')),
  source        text NOT NULL CHECK (source IN ('xlsx', 'manual')),
  drive_file_id text,                  -- оригиналот во Drive (xlsx или документот од кој се внесени прашањата)
  file_name     text,
  sheet_title   text,
  status        text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved')),
  created_by    bigint REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  approved_by   bigint REFERENCES users(id),
  approved_at   timestamptz,
  CHECK ((status = 'approved') = (approved_at IS NOT NULL))
);

CREATE TABLE audit_checklist_items (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  checklist_id bigint NOT NULL REFERENCES audit_checklists(id),
  seq          integer NOT NULL,
  section      text,
  code         text,
  requirement  text NOT NULL CHECK (btrim(requirement) <> ''),
  criteria     text,
  level        text,
  source_row   integer,              -- ред во xlsx
  problem      text,                 -- на пр. #REF! во ќелија: се прикажува, не се крие
  UNIQUE (checklist_id, seq)
);

CREATE TABLE audits (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  year          integer NOT NULL CHECK (year BETWEEN 2000 AND 2100),
  planned_month integer NOT NULL CHECK (planned_month BETWEEN 1 AND 12),
  kind          text NOT NULL DEFAULT 'internal_audit' CHECK (kind IN ('internal_audit', 'recall_test')),
  standard      text NOT NULL CHECK (standard IN ('ifs', 'globalgap')),
  area          text NOT NULL CHECK (btrim(area) <> ''),
  auditor_id    bigint NOT NULL REFERENCES users(id),
  checklist_id  bigint REFERENCES audit_checklists(id),
  independence_warning text,          -- ревизорот е одговорен за областа (предупредување, не забрана)
  status        text NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'in_progress', 'completed')),
  summary       text,
  completed_by  bigint REFERENCES users(id),
  completed_at  timestamptz,
  created_by    bigint REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  CHECK ((status = 'completed') = (completed_at IS NOT NULL))
);

CREATE TABLE audit_answers (
  audit_id    bigint NOT NULL REFERENCES audits(id),
  item_id     bigint NOT NULL REFERENCES audit_checklist_items(id),
  result      text NOT NULL CHECK (result IN ('C', 'NC', 'NA')),
  note        text,
  evidence    text,
  answered_by bigint REFERENCES users(id),
  answered_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (audit_id, item_id)
);

CREATE TABLE audit_findings (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  public_id      text NOT NULL UNIQUE,
  audit_id       bigint NOT NULL REFERENCES audits(id),
  item_id        bigint REFERENCES audit_checklist_items(id),
  description    text NOT NULL CHECK (btrim(description) <> ''),
  classification text NOT NULL CHECK (classification IN ('minor', 'major', 'critical')),
  responsible    text,
  due_date       date,
  evidence       text,
  nc_ref         text,               -- број на неусогласеноста/CAPA во Excel регистарот
  status         text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
  close_comment  text,
  closed_by      bigint REFERENCES users(id),
  closed_at      timestamptz,
  created_by     bigint REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (audit_id, item_id),
  CHECK ((status = 'closed') = (closed_at IS NOT NULL AND closed_by IS NOT NULL
         AND btrim(coalesce(close_comment, '')) <> '' AND btrim(coalesce(nc_ref, '')) <> ''))
);

CREATE FUNCTION audits_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
    RAISE EXCEPTION 'Записите од интерните проверки не се бришат (%).', TG_TABLE_NAME USING ERRCODE = 'P0001';
  END IF;
  -- Полињата на OLD се различни по табела: секоја проверка во своја гранка.
  IF TG_TABLE_NAME = 'audit_checklists' THEN
    IF OLD.status = 'approved' THEN
      RAISE EXCEPTION 'Одобрената чек-листа не се менува.' USING ERRCODE = 'P0001';
    END IF;
  ELSIF TG_TABLE_NAME = 'audit_checklist_items' THEN
    IF (SELECT status FROM audit_checklists WHERE id = OLD.checklist_id) = 'approved' THEN
      RAISE EXCEPTION 'Прашањата на одобрена чек-листа не се менуваат.' USING ERRCODE = 'P0001';
    END IF;
  ELSIF TG_TABLE_NAME = 'audits' THEN
    IF OLD.status = 'completed' THEN
      RAISE EXCEPTION 'Завршената проверка не се менува.' USING ERRCODE = 'P0001';
    END IF;
  ELSIF TG_TABLE_NAME = 'audit_answers' THEN
    IF (SELECT status FROM audits WHERE id = OLD.audit_id) = 'completed' THEN
      RAISE EXCEPTION 'Одговорите на завршена проверка не се менуваат.' USING ERRCODE = 'P0001';
    END IF;
  ELSIF TG_TABLE_NAME = 'audit_findings' THEN
    IF OLD.status = 'closed' THEN
      RAISE EXCEPTION 'Затворениот наод не се менува.' USING ERRCODE = 'P0001';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION audit_answers_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT status FROM audits WHERE id = NEW.audit_id) = 'completed' THEN
    RAISE EXCEPTION 'Одговорите на завршена проверка не се менуваат.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER audit_checklists_guard BEFORE UPDATE OR DELETE ON audit_checklists FOR EACH ROW EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audit_checklist_items_guard BEFORE UPDATE OR DELETE ON audit_checklist_items FOR EACH ROW EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audits_row_guard BEFORE UPDATE OR DELETE ON audits FOR EACH ROW EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audit_answers_guard BEFORE UPDATE OR DELETE ON audit_answers FOR EACH ROW EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audit_answers_insert BEFORE INSERT ON audit_answers FOR EACH ROW EXECUTE FUNCTION audit_answers_insert_guard();
CREATE TRIGGER audit_findings_guard BEFORE UPDATE OR DELETE ON audit_findings FOR EACH ROW EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audit_checklists_no_truncate BEFORE TRUNCATE ON audit_checklists FOR EACH STATEMENT EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audit_checklist_items_no_truncate BEFORE TRUNCATE ON audit_checklist_items FOR EACH STATEMENT EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audits_no_truncate BEFORE TRUNCATE ON audits FOR EACH STATEMENT EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audit_answers_no_truncate BEFORE TRUNCATE ON audit_answers FOR EACH STATEMENT EXECUTE FUNCTION audits_guard();
CREATE TRIGGER audit_findings_no_truncate BEFORE TRUNCATE ON audit_findings FOR EACH STATEMENT EXECUTE FUNCTION audits_guard();
