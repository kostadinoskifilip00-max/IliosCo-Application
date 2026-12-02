-- ФАЗА 6: лабораториски анализи (точка 19), без AI (одлука за провајдер по проверка на цената).
-- Критериумите ги внесува и одобрува човек, со задолжителен извор. Оценката ја пресметува базата
-- само од одобрен критериум; без него резултатот е „неоценето“. Ништо не се брише.

CREATE TABLE lab_criteria (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  category      text CHECK (category IN ('water', 'soil', 'final_product', 'microbiology', 'swab', 'other')),
  parameter     text NOT NULL CHECK (btrim(parameter) <> ''),
  unit          text NOT NULL DEFAULT '',
  min_value     numeric,
  max_value     numeric,
  source_note   text NOT NULL CHECK (btrim(source_note) <> ''),   -- пропис, спецификација или план
  created_by    bigint REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  approved_by   bigint REFERENCES users(id),
  approved_at   timestamptz,
  retired_by    bigint REFERENCES users(id),
  retired_at    timestamptz,
  retire_reason text,
  CHECK (min_value IS NOT NULL OR max_value IS NOT NULL),
  CHECK (min_value IS NULL OR max_value IS NULL OR min_value <= max_value),
  CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
  CHECK (retired_at IS NULL OR (approved_at IS NOT NULL AND btrim(coalesce(retire_reason, '')) <> ''))
);
-- Еден важечки критериум по параметар, единица и категорија (без категорија = за сите).
CREATE UNIQUE INDEX lab_criteria_one_active ON lab_criteria
  (lower(btrim(parameter)), lower(btrim(unit)), coalesce(category, ''))
  WHERE approved_at IS NOT NULL AND retired_at IS NULL;

CREATE TABLE lab_analyses (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  category       text NOT NULL CHECK (category IN ('water', 'soil', 'final_product', 'microbiology', 'swab', 'other')),
  subject        text,                      -- производ, објект, локација или место на брис
  sampled_on     date NOT NULL,
  analysed_on    date CHECK (analysed_on IS NULL OR analysed_on >= sampled_on),
  laboratory     text NOT NULL CHECK (btrim(laboratory) <> ''),
  report_no      text,
  drive_file_id  text,
  report_name    text,
  report_sha256  text REFERENCES stored_files(sha256),
  note           text,
  created_by     bigint REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  confirmed_by   bigint REFERENCES users(id),
  confirmed_at   timestamptz,
  CHECK ((confirmed_by IS NULL) = (confirmed_at IS NULL)),
  CHECK (report_sha256 IS NULL OR drive_file_id IS NOT NULL)
);

CREATE TABLE lab_results (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  analysis_id  bigint NOT NULL REFERENCES lab_analyses(id),
  parameter    text NOT NULL CHECK (btrim(parameter) <> ''),
  value_text   text NOT NULL CHECK (btrim(value_text) <> ''),
  value_num    numeric,                   -- само кога вредноста е чист број; „<0,01“, „н.д.“ остануваат текст
  unit         text NOT NULL DEFAULT '',
  criterion_id bigint REFERENCES lab_criteria(id),
  conformity   text CHECK (conformity IN ('conforming', 'non_conforming')),
  created_by   bigint REFERENCES users(id),
  created_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (conformity IS NULL OR criterion_id IS NOT NULL)    -- нема оценка без критериум
);
CREATE INDEX lab_results_analysis_idx ON lab_results (analysis_id);
CREATE INDEX lab_results_param_idx ON lab_results (lower(btrim(parameter)));

-- Критериум: одобрен се менува само со повлекување; нацрт може само да се одобри.
CREATE FUNCTION lab_criteria_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Критериумите не се бришат; одобрениот може да се повлече.' USING ERRCODE = 'P0001';
  END IF;
  IF (NEW.category, NEW.parameter, NEW.unit, NEW.min_value, NEW.max_value, NEW.source_note, NEW.created_by, NEW.created_at)
     IS DISTINCT FROM (OLD.category, OLD.parameter, OLD.unit, OLD.min_value, OLD.max_value, OLD.source_note, OLD.created_by, OLD.created_at) THEN
    RAISE EXCEPTION 'Критериумот не се менува; внесете нов и повлечете го стариот.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.approved_at IS NOT NULL AND (NEW.approved_at, NEW.approved_by) IS DISTINCT FROM (OLD.approved_at, OLD.approved_by) THEN
    RAISE EXCEPTION 'Одобрувањето на критериумот не се менува.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.retired_at IS NOT NULL THEN
    RAISE EXCEPTION 'Повлечен критериум не се менува.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER lab_criteria_guard BEFORE UPDATE OR DELETE ON lab_criteria
  FOR EACH ROW EXECUTE FUNCTION lab_criteria_guard();

-- Анализа: не се брише; потврдената не се менува.
CREATE FUNCTION lab_analyses_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Лабораториските анализи не се бришат.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.confirmed_at IS NOT NULL THEN
    RAISE EXCEPTION 'Анализата е потврдена и не се менува.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER lab_analyses_guard BEFORE UPDATE OR DELETE ON lab_analyses
  FOR EACH ROW EXECUTE FUNCTION lab_analyses_guard();

-- Резултат: оценката секогаш ја пресметува базата од важечкиот одобрен критериум
-- (прво за категоријата на анализата, па општ). По потврдата на анализата резултатите се заклучени.
CREATE FUNCTION lab_results_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE an record; crit record;
BEGIN
  SELECT id, category, confirmed_at INTO an FROM lab_analyses
   WHERE id = CASE WHEN TG_OP = 'DELETE' THEN OLD.analysis_id ELSE NEW.analysis_id END;
  IF an.confirmed_at IS NOT NULL THEN
    RAISE EXCEPTION 'Анализата е потврдена; резултатите не се менуваат.' USING ERRCODE = 'P0001';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.analysis_id, NEW.parameter, NEW.value_text, NEW.value_num, NEW.unit, NEW.created_by, NEW.created_at)
     IS DISTINCT FROM (OLD.analysis_id, OLD.parameter, OLD.value_text, OLD.value_num, OLD.unit, OLD.created_by, OLD.created_at) THEN
    RAISE EXCEPTION 'Резултатот не се менува; избришете го и внесете го повторно пред потврдата.' USING ERRCODE = 'P0001';
  END IF;
  SELECT * INTO crit FROM lab_criteria c
   WHERE c.approved_at IS NOT NULL AND c.retired_at IS NULL
     AND lower(btrim(c.parameter)) = lower(btrim(NEW.parameter))
     AND lower(btrim(c.unit)) = lower(btrim(NEW.unit))
     AND (c.category = an.category OR c.category IS NULL)
   ORDER BY c.category IS NULL LIMIT 1;
  NEW.criterion_id := crit.id;
  NEW.conformity := CASE
    WHEN crit.id IS NULL OR NEW.value_num IS NULL THEN NULL
    WHEN (crit.min_value IS NULL OR NEW.value_num >= crit.min_value)
     AND (crit.max_value IS NULL OR NEW.value_num <= crit.max_value) THEN 'conforming'
    ELSE 'non_conforming' END;
  RETURN NEW;
END $$;
CREATE TRIGGER lab_results_guard BEFORE INSERT OR UPDATE OR DELETE ON lab_results
  FOR EACH ROW EXECUTE FUNCTION lab_results_guard();

CREATE FUNCTION lab_no_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Лабораториските записи не се бришат (TRUNCATE).' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER lab_criteria_no_truncate BEFORE TRUNCATE ON lab_criteria FOR EACH STATEMENT EXECUTE FUNCTION lab_no_truncate();
CREATE TRIGGER lab_analyses_no_truncate BEFORE TRUNCATE ON lab_analyses FOR EACH STATEMENT EXECUTE FUNCTION lab_no_truncate();
CREATE TRIGGER lab_results_no_truncate BEFORE TRUNCATE ON lab_results FOR EACH STATEMENT EXECUTE FUNCTION lab_no_truncate();
