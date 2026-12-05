-- ФАЗА 10: регистрите се водат во апликацијата.
-- Одлука 05.12.2026: податоците од Excel регистрите се префрлаат во апликацијата, работата е само таму,
-- а документите ги генерира апликацијата. Excel датотеките остануваат во Drive како архива и не се менуваат.
--
-- Префрлањето е по регистар и го потврдува човек: последна синхронизација, копија од секоја изворна
-- датотека (доказ за состојбата при префрлањето), потврдени колони, па режим 'app'. Синхронизацијата
-- од Drive потоа го прескокнува регистарот (бира само mode = 'sync'), а редовите веќе не се бришат.

ALTER TABLE registers DROP CONSTRAINT registers_mode_check;
ALTER TABLE registers ADD CONSTRAINT registers_mode_check CHECK (mode IN ('external', 'sync', 'app'));

-- Регистар префрлен во апликацијата не се враќа на Drive.
CREATE FUNCTION registers_app_final() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.mode = 'app' AND NEW.mode <> 'app' THEN
    RAISE EXCEPTION 'Регистарот е префрлен во апликацијата и не се враќа на Drive.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER registers_app_final BEFORE UPDATE ON registers
  FOR EACH ROW EXECUTE FUNCTION registers_app_final();

-- Колоните на регистарот во апликацијата, по редоследот од Excel. Видот го потврдува човек при префрлањето.
CREATE TABLE register_columns (
  register_id bigint NOT NULL REFERENCES registers(id),
  position    integer NOT NULL CHECK (position >= 1),
  name        text NOT NULL CHECK (btrim(name) <> ''),
  kind        text NOT NULL DEFAULT 'text' CHECK (kind IN ('text', 'date', 'number', 'choice')),
  required    boolean NOT NULL DEFAULT false,
  choices     text[] CHECK (kind = 'choice' OR choices IS NULL),
  PRIMARY KEY (register_id, position),
  UNIQUE (register_id, name)
);

-- Префрлањето: кој, кога, колку редови, и копија од секоја изворна датотека во тој момент.
CREATE TABLE register_moves (
  register_id bigint PRIMARY KEY REFERENCES registers(id),
  rows_moved  integer NOT NULL CHECK (rows_moved >= 0),
  note        text,
  moved_by    bigint NOT NULL REFERENCES users(id),
  moved_at    timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE register_move_files (
  register_id bigint NOT NULL REFERENCES register_moves(register_id),
  source_id   bigint NOT NULL REFERENCES register_sources(id),
  sha256      text NOT NULL REFERENCES stored_files(sha256),
  mime_type   text NOT NULL,
  PRIMARY KEY (register_id, source_id)
);
CREATE FUNCTION register_moves_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Записот за префрлањето е доказ и не се менува ни брише (%).', TG_OP USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER register_moves_fixed BEFORE UPDATE OR DELETE ON register_moves
  FOR EACH ROW EXECUTE FUNCTION register_moves_fixed();
CREATE TRIGGER register_move_files_fixed BEFORE UPDATE OR DELETE ON register_move_files
  FOR EACH ROW EXECUTE FUNCTION register_moves_fixed();
CREATE TRIGGER register_columns_no_delete BEFORE DELETE ON register_columns
  FOR EACH ROW EXECUTE FUNCTION register_moves_fixed();

-- Записите: од Drive (извор, таб, ред) или внесени во апликацијата (број на запис, кој и кога).
-- При префрлањето секој постоечки ред добива број на запис; новите продолжуваат по ред.
ALTER TABLE register_records
  ALTER COLUMN source_id DROP NOT NULL,
  ALTER COLUMN sheet_title DROP NOT NULL,
  ALTER COLUMN row_number DROP NOT NULL,
  ADD COLUMN entry_no    integer CHECK (entry_no >= 1),
  ADD COLUMN created_by  bigint REFERENCES users(id),
  ADD COLUMN created_at  timestamptz,
  ADD COLUMN updated_by  bigint REFERENCES users(id),
  ADD COLUMN updated_at  timestamptz,
  ADD COLUMN voided_by   bigint REFERENCES users(id),
  ADD COLUMN voided_at   timestamptz,
  ADD COLUMN void_reason text CHECK (void_reason IS NULL OR btrim(void_reason) <> ''),
  ADD CONSTRAINT register_records_origin CHECK (
    (source_id IS NOT NULL AND row_number IS NOT NULL)
    OR (source_id IS NULL AND entry_no IS NOT NULL AND created_by IS NOT NULL AND created_at IS NOT NULL)),
  ADD CONSTRAINT register_records_void CHECK (
    (voided_at IS NULL) = (voided_by IS NULL) AND (voided_at IS NULL) = (void_reason IS NULL));
CREATE UNIQUE INDEX register_records_entry_no ON register_records (register_id, entry_no) WHERE entry_no IS NOT NULL;

-- Во регистар во апликацијата записите не се бришат (се поништуваат со причина), потеклото не се менува,
-- а поништениот запис останува каков што е (заклучувањето при годишно затворање е дозволено).
CREATE FUNCTION register_records_app_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF (SELECT mode FROM registers WHERE id = OLD.register_id) = 'app' THEN
      RAISE EXCEPTION 'Записите во регистар во апликацијата не се бришат; се поништуваат со причина.'
        USING ERRCODE = 'P0001';
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.register_id <> OLD.register_id
     OR NEW.source_id IS DISTINCT FROM OLD.source_id
     OR NEW.sheet_title IS DISTINCT FROM OLD.sheet_title
     OR NEW.row_number IS DISTINCT FROM OLD.row_number
     OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR (OLD.entry_no IS NOT NULL AND NEW.entry_no IS DISTINCT FROM OLD.entry_no) THEN
    RAISE EXCEPTION 'Потеклото и бројот на записот не се менуваат.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.voided_at IS NOT NULL
     AND (NEW.cells, NEW.occurred_on, NEW.status, NEW.responsible, NEW.closed_value, NEW.updated_by,
          NEW.updated_at, NEW.voided_by, NEW.voided_at, NEW.void_reason)
         IS DISTINCT FROM
         (OLD.cells, OLD.occurred_on, OLD.status, OLD.responsible, OLD.closed_value, OLD.updated_by,
          OLD.updated_at, OLD.voided_by, OLD.voided_at, OLD.void_reason) THEN
    RAISE EXCEPTION 'Поништениот запис не се менува.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER register_records_app_guard BEFORE UPDATE OR DELETE ON register_records
  FOR EACH ROW EXECUTE FUNCTION register_records_app_guard();

-- При префрлањето и заклучените редови (затворен период) добиваат број на запис. Тоа е единствената
-- дозволена промена на заклучен ред: сите други полиња мора да останат исти.
CREATE OR REPLACE FUNCTION registers_locked() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'register_records' THEN
    IF OLD.period_id IS NOT NULL THEN
      IF TG_OP = 'UPDATE' AND OLD.entry_no IS NULL AND NEW.entry_no IS NOT NULL
         AND (to_jsonb(NEW) - 'entry_no') = (to_jsonb(OLD) - 'entry_no') THEN
        RETURN NEW;
      END IF;
      RAISE EXCEPTION 'Редот е од затворен период и е заклучен.' USING ERRCODE = 'P0001';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  END IF;
  IF TG_TABLE_NAME = 'register_notices' THEN
    IF TG_OP = 'DELETE' OR OLD.status = 'closed' THEN
      RAISE EXCEPTION 'Известувањата не се бришат, а затвореното не се менува.' USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'Затворените периоди и замрзнатите копии не се менуваат ни бришат (%).', TG_OP
    USING ERRCODE = 'P0001';
END $$;
