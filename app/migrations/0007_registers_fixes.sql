-- ФАЗА 3: поправки од независниот преглед.

-- Ретки редови (само една ќелија) се бројат по извор и се прикажуваат, не се кријат тивко.
ALTER TABLE register_sources ADD COLUMN last_sparse integer;

-- Известување по извор и со отпечаток на разликата: затвореното известување не се отвора
-- повторно додека разликата во Drive е иста.
ALTER TABLE register_notices ADD COLUMN source_id bigint REFERENCES register_sources(id);
ALTER TABLE register_notices ADD COLUMN drive_state text;
DROP INDEX register_notices_one_open;
CREATE UNIQUE INDEX register_notices_one_open ON register_notices (register_id, period_id, source_id)
  WHERE status = 'open';

-- TRUNCATE ги заобиколува тригерите по ред: забранет како кај Audit Trail и копиите.
CREATE FUNCTION registers_no_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Регистрите, периодите и известувањата не се бришат (TRUNCATE).' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER register_records_no_truncate BEFORE TRUNCATE ON register_records
  FOR EACH STATEMENT EXECUTE FUNCTION registers_no_truncate();
CREATE TRIGGER periods_no_truncate BEFORE TRUNCATE ON periods
  FOR EACH STATEMENT EXECUTE FUNCTION registers_no_truncate();
CREATE TRIGGER register_period_files_no_truncate BEFORE TRUNCATE ON register_period_files
  FOR EACH STATEMENT EXECUTE FUNCTION registers_no_truncate();
CREATE TRIGGER register_notices_no_truncate BEFORE TRUNCATE ON register_notices
  FOR EACH STATEMENT EXECUTE FUNCTION registers_no_truncate();

-- Миграцијата 0006 му ги одзеде на Quality Manager одобрувањето и архивирањето во Годишна архива.
-- На постоечка инсталација (дозволите веќе постојат) тоа се запишува во Audit Trail.
INSERT INTO audit_log (actor_label, action, entity_type, entity_id, summary, after_data)
SELECT 'систем (миграција 0006)', 'role.permissions_changed', 'role', 'quality_manager',
       'Годишна архива: Quality Manager повеќе нема одобрување и архивирање (затворањето го одобрува раководството).',
       '{"module": "annual_archive", "can_approve": false, "can_archive": false}'::jsonb
 WHERE EXISTS (SELECT 1 FROM role_permissions);
