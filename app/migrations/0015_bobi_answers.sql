-- Промени по одговорите на ревизорот (02.12.2026).

-- „дневно - неделно“ дава две активности (дневна и неделна) со ист код: периодичноста е дел од клучот.
DROP INDEX activity_definitions_unique;
CREATE UNIQUE INDEX activity_definitions_unique
  ON activity_definitions (standard, source, coalesce(code_norm, ''), level, title, periodicity);

-- Наодот се затвора во два чекора: Quality Manager поднесува финален документ (потпишан),
-- раководството го одобрува затворањето. Без документ и одобрување наодот не е затворен.
ALTER TABLE audit_findings
  ADD COLUMN close_document_sha256 text REFERENCES stored_files(sha256),
  ADD COLUMN close_document_url    text,
  ADD COLUMN close_document_name   text,
  ADD COLUMN close_submitted_by    bigint REFERENCES users(id),
  ADD COLUMN close_submitted_at    timestamptz,
  ADD CONSTRAINT audit_findings_close_document CHECK (
    close_submitted_at IS NULL
    OR (close_submitted_by IS NOT NULL AND (close_document_sha256 IS NOT NULL OR close_document_url IS NOT NULL)));
-- Затворен = поднесен со документ + одобрен од друг корисник. NOT VALID: локалните тест-бази можеби имаат
-- наоди затворени по старото правило; новите и изменетите редови мора да го исполнуваат.
ALTER TABLE audit_findings ADD CONSTRAINT audit_findings_closed_approved CHECK (
  status <> 'closed' OR (close_submitted_at IS NOT NULL AND closed_by IS DISTINCT FROM close_submitted_by)) NOT VALID;

-- Одобрувањето на затворање (модул „Неусогласености и CAPA“, право „одобрување“) е само на раководството.
UPDATE role_permissions rp SET can_approve = false
  FROM roles r WHERE r.id = rp.role_id AND r.code = 'quality_manager' AND rp.module_code = 'capa' AND rp.can_approve;
INSERT INTO audit_log (actor_label, action, entity_type, entity_id, summary, after_data)
SELECT 'систем (миграција 0015)', 'role.permissions_changed', 'role', 'quality_manager',
       'Неусогласености и CAPA: одобрувањето на затворање е само на раководството (одговор на ревизорот, Ф7).',
       '{"module": "capa", "can_approve": false}'::jsonb
 WHERE EXISTS (SELECT 1 FROM role_permissions rp JOIN roles r ON r.id = rp.role_id
                WHERE r.code = 'quality_manager' AND rp.module_code = 'capa');
