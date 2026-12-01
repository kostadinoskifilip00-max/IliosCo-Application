-- ФАЗА 2: Reconciliation. Датотеките на верзиите во сила се споредуваат со Drive
-- (само читање) и секоја разлика станува известување што човек го затвора.
-- Проверките и известувањата не се бришат; затвореното известување не се менува.

CREATE TABLE reconcile_runs (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  started_at  timestamptz NOT NULL DEFAULT now(),
  started_by  bigint REFERENCES users(id),
  finished_at timestamptz,
  counts      jsonb NOT NULL DEFAULT '{}'::jsonb,
  error       text
);

-- Една проверка на една датотека. states е празна кога нема разлика.
CREATE TABLE reconcile_items (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id           bigint NOT NULL REFERENCES reconcile_runs(id),
  document_file_id bigint NOT NULL REFERENCES document_files(id),
  states           text[] NOT NULL CHECK (states <@ ARRAY['content_changed', 'moved', 'missing', 'unknown', 'error']),
  detail           text,
  name             text,
  parents          text[],
  md5              text,
  drive_revision_id text,
  drive_modified_at timestamptz,
  checked_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX reconcile_items_file_idx ON reconcile_items (document_file_id, id DESC);

CREATE TABLE reconcile_notices (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_file_id bigint NOT NULL REFERENCES document_files(id),
  kind             text NOT NULL CHECK (kind IN ('content_changed', 'moved', 'missing', 'unknown')),
  detail           text NOT NULL,
  first_run_id     bigint NOT NULL REFERENCES reconcile_runs(id),
  last_run_id      bigint NOT NULL REFERENCES reconcile_runs(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
  closed_by        bigint REFERENCES users(id),
  closed_at        timestamptz,
  close_comment    text,
  CHECK ((status = 'closed') = (closed_by IS NOT NULL AND closed_at IS NOT NULL
                                AND coalesce(btrim(close_comment), '') <> ''))
);
-- Едно отворено известување по датотека и вид; повторниот наод само го освежува.
CREATE UNIQUE INDEX reconcile_notices_one_open ON reconcile_notices (document_file_id, kind) WHERE status = 'open';

CREATE FUNCTION reconcile_no_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Записите од проверката со Drive не се бришат (%).', TG_OP USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER reconcile_runs_no_delete BEFORE DELETE ON reconcile_runs
  FOR EACH ROW EXECUTE FUNCTION reconcile_no_delete();
CREATE TRIGGER reconcile_items_no_change BEFORE UPDATE OR DELETE ON reconcile_items
  FOR EACH ROW EXECUTE FUNCTION reconcile_no_delete();
CREATE TRIGGER reconcile_notices_no_delete BEFORE DELETE ON reconcile_notices
  FOR EACH ROW EXECUTE FUNCTION reconcile_no_delete();
CREATE TRIGGER reconcile_no_truncate BEFORE TRUNCATE ON reconcile_runs
  FOR EACH STATEMENT EXECUTE FUNCTION reconcile_no_delete();
CREATE TRIGGER reconcile_items_no_truncate BEFORE TRUNCATE ON reconcile_items
  FOR EACH STATEMENT EXECUTE FUNCTION reconcile_no_delete();
CREATE TRIGGER reconcile_notices_no_truncate BEFORE TRUNCATE ON reconcile_notices
  FOR EACH STATEMENT EXECUTE FUNCTION reconcile_no_delete();

-- Отворено известување: се освежува или се затвора. Затвореното е конечно.
CREATE FUNCTION reconcile_notices_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status = 'closed' THEN
    RAISE EXCEPTION 'Затвореното известување не се менува.' USING ERRCODE = 'P0001';
  END IF;
  IF NEW.document_file_id <> OLD.document_file_id OR NEW.kind <> OLD.kind OR NEW.first_run_id <> OLD.first_run_id
     OR NEW.created_at <> OLD.created_at THEN
    RAISE EXCEPTION 'Видот и потеклото на известувањето не се менуваат.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER reconcile_notices_guard BEFORE UPDATE ON reconcile_notices
  FOR EACH ROW EXECUTE FUNCTION reconcile_notices_guard();
