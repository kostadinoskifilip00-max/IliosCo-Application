-- ФАЗА 4: календар на активности и центар за задачи (точки 14, 15, 24).
-- Дефинициите се предлози од Master Mapping; стануваат активни дури кога овластено лице
-- ќе ги потврди (точка 30.12). Задачите се затвораат само со доказ и потоа не се менуваат.

CREATE TABLE activity_definitions (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  standard            text NOT NULL CHECK (standard IN ('ifs', 'globalgap')),
  source              text NOT NULL CHECK (source IN ('tab', 'raspored', 'gg_list', 'review')),
  source_ref          text NOT NULL,             -- таб и ред во Master Mapping
  code                text,
  code_norm           text,
  title               text NOT NULL,
  level               text NOT NULL DEFAULT 'fill' CHECK (level IN ('fill', 'control', 'verify', 'review')),
  periodicity         text NOT NULL CHECK (periodicity IN
                        ('daily', 'weekly', 'twice_monthly', 'monthly', 'quarterly', 'yearly', 'event')),
  periodicity_text    text,                      -- како што пишува во табелата
  responsible_text    text,
  control_text        text,
  evidence_text       text,
  drive_url           text,
  document_id         bigint REFERENCES documents(id),
  register_id         bigint REFERENCES registers(id),
  anchor_date         date,                      -- прв рок; од него се пресметуваат следните
  responsible_user_id bigint REFERENCES users(id),
  is_active           boolean NOT NULL DEFAULT false,
  confirmed_by        bigint REFERENCES users(id),
  confirmed_at        timestamptz,
  deactivated_at      timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (standard, source, code_norm, level, title),
  CHECK (NOT is_active OR (responsible_user_id IS NOT NULL AND confirmed_by IS NOT NULL
                           AND (periodicity = 'event' OR anchor_date IS NOT NULL)))
);

CREATE TABLE activity_tasks (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  definition_id  bigint NOT NULL REFERENCES activity_definitions(id),
  due_on         date NOT NULL,
  -- cancelled: идни задачи на деактивирана дефиниција (погрешно потврдена), со причина во note.
  status         text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled')),
  evidence_kind  text CHECK (evidence_kind IN ('link', 'record', 'file')),
  evidence_ref   text,
  evidence_sha256 text REFERENCES stored_files(sha256),
  note           text,
  done_by        bigint REFERENCES users(id),
  done_at        timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (definition_id, due_on),
  -- Без „тивко“ затворање: затворена задача секогаш има доказ (одлука на Боби, прашање 13).
  CHECK (status <> 'done' OR (evidence_kind IS NOT NULL AND evidence_ref IS NOT NULL
                              AND done_by IS NOT NULL AND done_at IS NOT NULL)),
  CHECK (status <> 'cancelled' OR (note IS NOT NULL AND done_by IS NOT NULL AND done_at IS NOT NULL))
);
CREATE INDEX activity_tasks_due_idx ON activity_tasks (due_on) WHERE status = 'open';

CREATE FUNCTION activity_tasks_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Задачите не се бришат.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.status <> 'open' THEN
    RAISE EXCEPTION 'Затворена задача не се менува.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER activity_tasks_guard BEFORE UPDATE OR DELETE ON activity_tasks
  FOR EACH ROW EXECUTE FUNCTION activity_tasks_guard();

CREATE FUNCTION activities_no_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Дефинициите и задачите не се бришат; дефиниција се деактивира.' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER activity_definitions_no_delete BEFORE DELETE ON activity_definitions
  FOR EACH ROW EXECUTE FUNCTION activities_no_delete();
CREATE TRIGGER activity_definitions_no_truncate BEFORE TRUNCATE ON activity_definitions
  FOR EACH STATEMENT EXECUTE FUNCTION activities_no_delete();
CREATE TRIGGER activity_tasks_no_truncate BEFORE TRUNCATE ON activity_tasks
  FOR EACH STATEMENT EXECUTE FUNCTION activities_no_delete();

-- Дефиниција на активност потврдуваат Quality Manager и контролорот на документи (Боби, прашање 12).
-- На постоечка инсталација контролорот на документи досега немаше пристап до календарот.
UPDATE role_permissions rp SET can_read = true, can_approve = true
  FROM roles r WHERE r.id = rp.role_id AND r.code = 'document_controller' AND rp.module_code = 'calendar';
INSERT INTO audit_log (actor_label, action, entity_type, entity_id, summary, after_data)
SELECT 'систем (миграција 0008)', 'role.permissions_changed', 'role', 'document_controller',
       'Календар: контролорот на документи може да чита и да потврдува дефиниции на активности.',
       '{"module": "calendar", "can_read": true, "can_approve": true}'::jsonb
 WHERE EXISTS (SELECT 1 FROM role_permissions rp JOIN roles r ON r.id = rp.role_id
                WHERE r.code = 'document_controller' AND rp.module_code = 'calendar');
