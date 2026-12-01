-- Тестови за предлог-шемата (docs/schema-predlog.sql).
-- Се извршуваат на празна тест-база по миграциите 0001, 0002 и 0003:
--   psql "$TEST_DATABASE_URL" -v ON_ERROR_STOP=1 -f app/migrations/0001_core.sql \
--        -f app/migrations/0002_discovery.sql -f app/migrations/0003_document_control.sql \
--        -f docs/schema-predlog.sql -f docs/schema-predlog-tests.sql
-- Деталните проверки на документите (миграција 0003) се во tests/test_documents.py.
-- Секој тест печати „OK: …“; првиот неуспех ја прекинува скриптата.

\set ON_ERROR_STOP on
SET client_min_messages = notice;

CREATE FUNCTION pg_temp.expect_error(stmt text, expected_state text, label text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE stmt;
  EXCEPTION WHEN OTHERS THEN
    IF SQLSTATE = expected_state THEN
      RAISE NOTICE 'OK: % (%)', label, SQLERRM;
      RETURN;
    END IF;
    RAISE EXCEPTION 'НЕУСПЕХ: % — очекувано %, добиено % (%)', label, expected_state, SQLSTATE, SQLERRM
      USING ERRCODE = 'ZZ001';
  END;
  RAISE EXCEPTION 'НЕУСПЕХ: % — очекувана грешка %, а наредбата успеа', label, expected_state USING ERRCODE = 'ZZ001';
END $$;

CREATE FUNCTION pg_temp.expect_true(cond boolean, label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF cond IS NOT TRUE THEN
    RAISE EXCEPTION 'НЕУСПЕХ: %', label USING ERRCODE = 'ZZ002';
  END IF;
  RAISE NOTICE 'OK: %', label;
END $$;

-- ---------------------------------------------------------------- подготовка
INSERT INTO users (email, full_name, password_hash) VALUES
  ('qm@ilios.mk', 'Менаџер квалитет', 'x'), ('op@ilios.mk', 'Оператор', 'x');
INSERT INTO standards (code, name, version) VALUES ('IFS', 'IFS Food', 'v8'), ('GLOBALGAP', 'GlobalG.A.P.', 'по договор');

INSERT INTO documents (original_code, title, doc_type, standard, created_by)
VALUES ('PR-01', 'Контрола на документи', 'процедура', 'ifs', (SELECT id FROM users WHERE email = 'qm@ilios.mk'));
INSERT INTO document_versions (document_id, version_label, status, change_type, approved_by, approved_on)
SELECT d.id, v.label, 'approved', v.ct, u.id, DATE '2025-01-10'
  FROM documents d, users u, (VALUES ('01', 'initial'), ('02', 'formal_revision')) v(label, ct)
 WHERE d.original_code = 'PR-01' AND u.email = 'qm@ilios.mk';

-- ---------------------------------------------------------------- документи и верзии
SELECT activate_document_version((SELECT id FROM document_versions WHERE version_label = '01'), DATE '2025-02-01');
SELECT activate_document_version((SELECT id FROM document_versions WHERE version_label = '02'), DATE '2026-03-01');
SELECT pg_temp.expect_true(
  (SELECT count(*) = 1 FROM document_versions WHERE status = 'active')
  AND (SELECT status = 'superseded' AND effective_to = DATE '2026-02-28' FROM document_versions WHERE version_label = '01'),
  'нова верзија ја заменува старата атомски (стара: superseded, важи до 28.02.2026)');
SELECT pg_temp.expect_true((SELECT version_label = '02' FROM v_master_mapping),
  'Master Mapping ја покажува само активната верзија');
SELECT pg_temp.expect_true((SELECT count(*) = 1 FROM v_archive_superseded WHERE version_label = '01'),
  'Архива А ја содржи заменетата верзија');
SELECT pg_temp.expect_error(
  $q$UPDATE document_versions SET status = 'active', effective_from = DATE '2025-02-01' WHERE version_label = '01'$q$,
  'P0001', 'заменетата верзија е затворена и не станува повторно активна');
SELECT pg_temp.expect_error(
  $q$INSERT INTO document_versions (document_id, version_label, status, change_type, approved_by, approved_on, effective_from)
     SELECT id, '99', 'active', 'content', created_by, DATE '2026-03-01', DATE '2026-03-01' FROM documents$q$,
  '23505', 'две активни верзии на ист документ не се дозволени');
INSERT INTO document_versions (document_id, version_label, change_type)
SELECT id, '03-нацрт', 'content' FROM documents WHERE original_code = 'PR-01';
SELECT pg_temp.expect_error(
  $q$SELECT activate_document_version((SELECT id FROM document_versions WHERE version_label = '03-нацрт'), DATE '2026-06-01')$q$,
  'P0001', 'нацрт не може да стане активен без одобрување');
SELECT pg_temp.expect_error(
  $q$INSERT INTO documents (original_code, title, doc_type) VALUES ('pr-01', 'Дупликат', 'процедура')$q$,
  '23505', 'ист код за два активни документи не е дозволен');
SELECT pg_temp.expect_true((SELECT public_id LIKE 'ILS-D-%' FROM documents WHERE original_code = 'PR-01'),
  'стабилен интерен Document ID (ILS-D-…)');

-- ---------------------------------------------------------------- регистри
INSERT INTO registers (code, name, standard_code, mode, mode_approved_by)
VALUES ('REG-PRIEM', 'Регистар на прием', 'IFS', 'MIRROR', (SELECT id FROM users WHERE email = 'qm@ilios.mk'));
INSERT INTO register_sources (register_id, drive_file_id, sheet_title)
SELECT id, '1DriveSheetPriem000000000000000001', '2026' FROM registers WHERE code = 'REG-PRIEM';
INSERT INTO registers (code, name, standard_code, mode, mode_approved_by)
VALUES ('REG-DUPLIKAT', 'Паралелен регистар', 'IFS', 'MIRROR', (SELECT id FROM users WHERE email = 'qm@ilios.mk'));
SELECT pg_temp.expect_error(
  $q$INSERT INTO register_sources (register_id, drive_file_id, sheet_title)
     SELECT id, '1DriveSheetPriem000000000000000001', '2026' FROM registers WHERE code = 'REG-DUPLIKAT'$q$,
  '23505', 'ист Drive фајл и таб не може да биде извор на два регистри');
SELECT pg_temp.expect_error(
  $q$INSERT INTO registers (code, name, mode, mode_approved_by)
     SELECT 'REG-M', 'Мигриран без датум', 'MIGRATED', id FROM users WHERE email = 'qm@ilios.mk'$q$,
  '23514', 'мигриран регистар мора да има датум на миграција');

INSERT INTO periods (standard_code, year) VALUES ('IFS', 2025), ('IFS', 2026);
INSERT INTO register_records (register_id, record_no, occurred_on, standard_code, status, document_version_id, data)
SELECT r.id, 'P-2025-001', DATE '2025-05-10', 'IFS', 'completed', v.id, '{"количина": 100}'::jsonb
  FROM registers r, document_versions v WHERE r.code = 'REG-PRIEM' AND v.version_label = '01';
INSERT INTO register_records (register_id, record_no, occurred_on, standard_code, status, data)
SELECT id, 'P-2025-002', DATE '2025-06-11', 'IFS', 'completed', '{"количина": 50}'::jsonb
  FROM registers WHERE code = 'REG-PRIEM';
SELECT pg_temp.expect_true((SELECT year = 2025 FROM register_records WHERE record_no = 'P-2025-001'),
  'годината се пресметува од датумот на настанување');
SELECT pg_temp.expect_error(
  $q$UPDATE register_records SET data = '{"количина": 999}' WHERE record_no = 'P-2025-001'$q$,
  'P0001', 'завршен запис не се препишува тивко');
SELECT pg_temp.expect_error($q$DELETE FROM register_records WHERE record_no = 'P-2025-001'$q$,
  'P0001', 'записите не се бришат');
UPDATE register_records SET status = 'void' WHERE record_no = 'P-2025-002';
SELECT pg_temp.expect_true((SELECT status = 'void' FROM register_records WHERE record_no = 'P-2025-002'),
  'запис може да се поништи (void) додека годината е отворена');
INSERT INTO register_record_versions (record_id, version_no, data, reason, changed_by)
SELECT r.id, 2, '{"количина": 101}'::jsonb, 'Грешка во пишување', u.id
  FROM register_records r, users u WHERE r.record_no = 'P-2025-001' AND u.email = 'qm@ilios.mk';
SELECT pg_temp.expect_true((SELECT count(*) = 1 FROM register_record_versions), 'корекција како нова верзија');

-- ---------------------------------------------------------------- неусогласености и CAPA
INSERT INTO nonconformities (public_id, raised_on, standard_code, source, description, classification)
VALUES ('NC-2025-01', DATE '2025-11-03', 'IFS', 'интерна контрола', 'Недостасува запис', 'мала'),
       ('NC-2025-02', DATE '2025-09-01', 'IFS', 'интерен аудит', 'Затворен наод', 'мала');
INSERT INTO capa_actions (nonconformity_id, kind, description, responsible_user_id, due_on)
SELECT n.id, 'corrective', 'Обука', u.id, DATE '2026-01-31'
  FROM nonconformities n, users u WHERE n.public_id = 'NC-2025-01' AND u.email = 'op@ilios.mk';
INSERT INTO capa_actions (nonconformity_id, kind, description, responsible_user_id, due_on, status, closed_on)
SELECT n.id, 'corrective', 'Поправено', u.id, DATE '2025-10-01', 'closed', DATE '2025-10-01'
  FROM nonconformities n, users u WHERE n.public_id = 'NC-2025-02' AND u.email = 'op@ilios.mk';

-- ---------------------------------------------------------------- годишно затворање
SELECT pg_temp.expect_error(
  $q$SELECT close_period((SELECT id FROM periods WHERE year = 2025), (SELECT id FROM users WHERE email = 'qm@ilios.mk'))$q$,
  'P0001', 'годината не се затвора без одобрение');
INSERT INTO annual_closings (period_id, prepared_by, report, approved_by, approved_at)
SELECT p.id, u.id, '{"open_capa": 1}'::jsonb, u.id, now()
  FROM periods p, users u WHERE p.year = 2025 AND u.email = 'qm@ilios.mk';
SELECT pg_temp.expect_true(
  (SELECT close_period((SELECT id FROM periods WHERE year = 2025), (SELECT id FROM users WHERE email = 'qm@ilios.mk')) = 1),
  'затворање: 1 отворена CAPA е пренесена, не е архивирана');
SELECT pg_temp.expect_true(
  (SELECT carried_over_to_year = 2026 AND status = 'open' FROM capa_actions WHERE description = 'Обука'),
  'отворената CAPA продолжува во 2026 со оригиналниот датум');
SELECT pg_temp.expect_true((SELECT count(*) = 1 FROM periods WHERE year = 2026), 'новата година постои (без нов регистар)');
SELECT pg_temp.expect_true((SELECT count(*) = 2 FROM v_archive_annual), 'Архива Б ги содржи записите од 2025');
SELECT pg_temp.expect_error($q$UPDATE register_records SET status = 'void' WHERE record_no = 'P-2025-001'$q$,
  'P0001', 'запис од затворена година е заклучен');
SELECT pg_temp.expect_error(
  $q$INSERT INTO register_records (register_id, record_no, occurred_on, standard_code, status)
     SELECT id, 'P-2025-099', DATE '2025-12-30', 'IFS', 'completed' FROM registers WHERE code = 'REG-PRIEM'$q$,
  'P0001', 'нов запис во затворена година не е дозволен');
SELECT pg_temp.expect_error(
  $q$INSERT INTO register_record_versions (record_id, version_no, data, reason, changed_by)
     SELECT r.id, 3, '{}'::jsonb, 'Корекција', u.id FROM register_records r, users u
      WHERE r.record_no = 'P-2025-001' AND u.email = 'op@ilios.mk'$q$,
  'P0001', 'корекција во затворена година бара одобрение');
INSERT INTO register_record_versions (record_id, version_no, data, reason, changed_by, approved_by)
SELECT r.id, 3, '{"количина": 102}'::jsonb, 'Корекција по аудит', o.id, q.id
  FROM register_records r, users o, users q
 WHERE r.record_no = 'P-2025-001' AND o.email = 'op@ilios.mk' AND q.email = 'qm@ilios.mk';
SELECT pg_temp.expect_true((SELECT count(*) = 2 FROM register_record_versions), 'одобрена корекција е дозволена и документирана');
SELECT pg_temp.expect_error($q$UPDATE capa_actions SET description = 'x' WHERE description = 'Поправено'$q$,
  'P0001', 'затворена CAPA од затворена година е заклучена');
UPDATE capa_actions SET status = 'done' WHERE description = 'Обука';
SELECT pg_temp.expect_true((SELECT status = 'done' FROM capa_actions WHERE description = 'Обука'),
  'пренесената отворена CAPA и понатаму се ажурира');

-- ---------------------------------------------------------------- лабораторија и AI
INSERT INTO lab_analyses (category, sampled_on, laboratory) VALUES ('water', DATE '2026-04-02', 'Акредитирана лабораторија');
INSERT INTO lab_criteria (parameter, unit, max_value, source_note) VALUES ('Нитрати', 'mg/l', 50, 'Пропис за вода за пиење');
SELECT pg_temp.expect_error(
  $q$INSERT INTO lab_results (analysis_id, parameter, value_text, source, conformity, confirmed_by)
     SELECT a.id, 'Нитрати', '12', 'manual', 'conforming', u.id FROM lab_analyses a, users u WHERE u.email = 'qm@ilios.mk'$q$,
  'P0001', 'нема оценка на усогласеност без критериум (тригер; CHECK е втора заштита)');
SELECT pg_temp.expect_error(
  $q$INSERT INTO lab_results (analysis_id, parameter, value_text, source, criterion_id, conformity, confirmed_by)
     SELECT a.id, 'Нитрати', '12', 'manual', c.id, 'conforming', u.id
       FROM lab_analyses a, lab_criteria c, users u WHERE u.email = 'qm@ilios.mk'$q$,
  'P0001', 'нема оценка со неодобрен критериум');
INSERT INTO lab_extractions (analysis_id, payload, model) SELECT id, '{"Нитрати": "12 mg/l"}', 'ai' FROM lab_analyses;
SELECT pg_temp.expect_error(
  $q$INSERT INTO lab_results (analysis_id, parameter, value_text, source, extraction_id, confirmed_by)
     SELECT a.id, 'Нитрати', '12', 'ai_confirmed', e.id, u.id
       FROM lab_analyses a, lab_extractions e, users u WHERE u.email = 'qm@ilios.mk'$q$,
  'P0001', 'AI предлог не станува резултат без потврда');
UPDATE lab_extractions SET status = 'confirmed', reviewed_by = (SELECT id FROM users WHERE email = 'qm@ilios.mk'),
       reviewed_at = now();
UPDATE lab_criteria SET approved_by = (SELECT id FROM users WHERE email = 'qm@ilios.mk');
INSERT INTO lab_results (analysis_id, parameter, value_text, value_num, unit, source, extraction_id, criterion_id,
                         conformity, confirmed_by)
SELECT a.id, 'Нитрати', '12', 12, 'mg/l', 'ai_confirmed', e.id, c.id, 'conforming', u.id
  FROM lab_analyses a, lab_extractions e, lab_criteria c, users u WHERE u.email = 'qm@ilios.mk';
SELECT pg_temp.expect_true((SELECT count(*) = 1 FROM lab_results), 'потврден AI резултат со одобрен критериум');

-- ---------------------------------------------------------------- активности и KPI
SELECT pg_temp.expect_error(
  $q$INSERT INTO activity_definitions (name, document_id, periodicity, periodicity_source, is_active)
     SELECT 'Месечна контрола', id, 'FREQ=MONTHLY', 'PR-01, точка 5', true FROM documents$q$,
  '23514', 'активност не се вклучува без потврда');
SELECT pg_temp.expect_error(
  $q$INSERT INTO kpi_definitions (code, name, methodology, source_view, unit) VALUES ('x', 'X', 'кратко', 'v', '%')$q$,
  '23514', 'KPI без опишана методологија не е дозволен');

-- ---------------------------------------------------------------- зачувани датотеки
SELECT pg_temp.expect_error(
  $q$INSERT INTO stored_files (sha256, size_bytes, mime_type, content)
     VALUES (repeat('0', 64), 3, 'application/pdf', '\x010203'::bytea)$q$,
  '23514', 'датотека со погрешен SHA-256 не се прифаќа');
INSERT INTO stored_files (sha256, size_bytes, mime_type, content)
VALUES (encode(sha256('\x010203'::bytea), 'hex'), 3, 'application/pdf', '\x010203'::bytea);
SELECT pg_temp.expect_error($q$UPDATE stored_files SET mime_type = 'text/plain'$q$,
  'P0001', 'зачувана датотека не се менува');
SELECT pg_temp.expect_error($q$DELETE FROM stored_files$q$, 'P0001', 'зачувана датотека не се брише');
SELECT pg_temp.expect_error(
  $q$INSERT INTO document_files (document_version_id, drive_file_id, frozen_at)
     VALUES ((SELECT id FROM document_versions ORDER BY id LIMIT 1), 'f-x', now())$q$,
  '23514', 'замрзнување без зачувана копија не е дозволено');
SELECT pg_temp.expect_error(
  $q$INSERT INTO evidence_files (entity_type, entity_id, file_name, uploaded_by)
     SELECT 'capa_action', 1, 'x.pdf', id FROM users WHERE email = 'qm@ilios.mk'$q$,
  '23514', 'доказ без линк и без зачувана датотека не е дозволен');

-- ---------------------------------------------------------------- Master Mapping: апликацијата е главна
INSERT INTO master_mapping_sync_runs (kind, sheet_file_id, sheet_title, started_by)
SELECT 'cutover', 'sheet-1', 'Master Mapping', id FROM users WHERE email = 'qm@ilios.mk';
SELECT pg_temp.expect_error(
  $q$INSERT INTO master_mapping_sync_runs (kind, sheet_file_id, sheet_title)
     VALUES ('sync', 'sheet-1', 'Master Mapping')$q$,
  '23505', 'само едно запишување во Sheet-от во исто време');
SELECT pg_temp.expect_error(
  $q$UPDATE master_mapping_sync_runs SET status = 'completed', finished_at = now()$q$,
  '23514', 'запишувањето не завршува без копија од Sheet-от');
INSERT INTO master_mapping_drifts (sync_run_id, sheet_row, found)
SELECT id, 7, '{"Код": "PR-01", "Верзија": "03"}' FROM master_mapping_sync_runs;
SELECT pg_temp.expect_error(
  $q$INSERT INTO master_mapping_sheet_rows (document_id, sheet_row, values_written, values_sha256, sync_run_id)
     SELECT (SELECT id FROM documents WHERE original_code = 'PR-01' ORDER BY id LIMIT 1), 2, '{}',
            repeat('a', 64), id FROM master_mapping_sync_runs$q$,
  'P0001', 'нема запишување во Sheet-от додека има нерешена рачна измена');
UPDATE master_mapping_drifts SET resolution = 'overwritten', resolved_at = now(),
       resolved_by = (SELECT id FROM users WHERE email = 'qm@ilios.mk');
INSERT INTO master_mapping_sheet_rows (document_id, sheet_row, values_written, values_sha256, sync_run_id)
SELECT (SELECT id FROM documents WHERE original_code = 'PR-01' ORDER BY id LIMIT 1), 2, '{}',
       repeat('a', 64), id FROM master_mapping_sync_runs;
UPDATE master_mapping_sync_runs SET status = 'completed', finished_at = now(), rows_written = 1,
       sheet_snapshot_sha256 = (SELECT sha256 FROM stored_files LIMIT 1);
SELECT pg_temp.expect_true((SELECT count(*) = 1 FROM master_mapping_sheet_rows),
  'запишување по одлуката за рачната измена');
SELECT pg_temp.expect_error($q$UPDATE master_mapping_sheet_rows SET sheet_row = 3$q$,
  'P0001', 'ред не се запишува надвор од запишување во тек');
SELECT pg_temp.expect_error(
  $q$INSERT INTO master_mapping_sync_runs (kind, sheet_file_id, sheet_title, status, finished_at, sheet_snapshot_sha256)
     SELECT 'cutover', 'sheet-1', 'Master Mapping', 'completed', now(), sha256 FROM stored_files LIMIT 1$q$,
  '23505', 'преминот кон апликацијата како главна се прави само еднаш');

SELECT 'СИТЕ ТЕСТОВИ ЗА ПРЕДЛОГ-ШЕМАТА СЕ УСПЕШНИ' AS rezultat;
