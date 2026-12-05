-- ФАЗА 10: „+ Задача“: налози и задачи со итност, статус, рок, одговорен, повеќе датотеки и документ.
-- Видови: налог за набавки, обука и интерна ревизија (секој запишува ред во својот регистар во
-- апликацијата) и задача од мастер-планот. „За веднаш“ е итен налог без претходно планиран циклус;
-- планираните задачи од календарот (activity_tasks) остануваат какви што се.

CREATE TABLE work_seq (
  kind  text NOT NULL,
  year  integer NOT NULL,
  last  integer NOT NULL DEFAULT 0 CHECK (last >= 0),
  PRIMARY KEY (kind, year)
);

CREATE TABLE work_items (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  public_no      text NOT NULL UNIQUE,
  kind           text NOT NULL CHECK (kind IN ('purchase_order', 'training', 'internal_audit', 'task')),
  urgency        text NOT NULL DEFAULT 'regular' CHECK (urgency IN ('urgent', 'regular')),
  status         text NOT NULL DEFAULT 'open'
                 CHECK (status IN ('open', 'in_progress', 'postponed', 'closed', 'cancelled')),
  title          text NOT NULL CHECK (btrim(title) <> ''),
  due_on         date NOT NULL,
  assignee_id    bigint REFERENCES users(id),
  definition_id  bigint REFERENCES activity_definitions(id),
  parent_id      bigint REFERENCES work_items(id),
  register_id    bigint REFERENCES registers(id),
  record_id      bigint REFERENCES register_records(id),
  note           text,
  status_note    text,                 -- причина за одлагање или откажување, белешка при затворање
  created_by     bigint NOT NULL REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_by     bigint REFERENCES users(id),
  updated_at     timestamptz,
  closed_by      bigint REFERENCES users(id),
  closed_at      timestamptz,
  CHECK ((register_id IS NULL) = (record_id IS NULL)),
  CHECK ((status IN ('closed', 'cancelled')) = (closed_at IS NOT NULL AND closed_by IS NOT NULL)),
  CHECK (status NOT IN ('postponed', 'cancelled') OR btrim(coalesce(status_note, '')) <> '')
);
CREATE INDEX work_items_open_idx ON work_items (due_on) WHERE status IN ('open', 'in_progress', 'postponed');
CREATE INDEX work_items_assignee_idx ON work_items (assignee_id) WHERE status IN ('open', 'in_progress', 'postponed');

CREATE TABLE work_item_files (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  work_item_id  bigint NOT NULL REFERENCES work_items(id),
  sha256        text NOT NULL REFERENCES stored_files(sha256),
  file_name     text NOT NULL CHECK (btrim(file_name) <> ''),
  mime_type     text NOT NULL,
  uploaded_by   bigint NOT NULL REFERENCES users(id),
  uploaded_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX work_item_files_item_idx ON work_item_files (work_item_id);

-- Ништо не се брише. Затворена или откажана задача не се менува, а бројот, видот и потеклото се фиксни.
CREATE FUNCTION work_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Задачите и нивните датотеки не се бришат.' USING ERRCODE = 'P0001';
  END IF;
  IF TG_TABLE_NAME = 'work_item_files' THEN
    RAISE EXCEPTION 'Прикачената датотека не се менува.' USING ERRCODE = 'P0001';
  END IF;
  IF NEW.public_no <> OLD.public_no OR NEW.kind <> OLD.kind OR NEW.created_by <> OLD.created_by
     OR NEW.created_at <> OLD.created_at OR NEW.register_id IS DISTINCT FROM OLD.register_id
     OR NEW.record_id IS DISTINCT FROM OLD.record_id OR NEW.parent_id IS DISTINCT FROM OLD.parent_id THEN
    RAISE EXCEPTION 'Бројот, видот и потеклото на задачата не се менуваат.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.status IN ('closed', 'cancelled') THEN
    RAISE EXCEPTION 'Затворена или откажана задача не се менува.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER work_items_guard BEFORE UPDATE OR DELETE ON work_items
  FOR EACH ROW EXECUTE FUNCTION work_guard();
CREATE TRIGGER work_item_files_guard BEFORE UPDATE OR DELETE ON work_item_files
  FOR EACH ROW EXECUTE FUNCTION work_guard();
