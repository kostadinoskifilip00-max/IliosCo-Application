-- ФАЗА 2: контрола на документи.
-- Оригиналите остануваат во Google Drive; апликацијата води стабилен Document ID,
-- верзии, одобрувања и замрзнати копии. Master Mapping е погледот v_master_mapping.

-- ---------------------------------------------------------------- зачувани датотеки
-- Замрзнати копии и докази. Содржината е врзана за SHA-256 и не се менува;
-- иста содржина се чува еднаш (одлука од 01.12.2026: во базата, не во Drive).
CREATE TABLE stored_files (
  sha256      text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  size_bytes  bigint NOT NULL CHECK (size_bytes BETWEEN 0 AND 26214400),
  mime_type   text NOT NULL,
  content     bytea NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  created_by  bigint REFERENCES users(id),
  CHECK (octet_length(content) = size_bytes),
  CHECK (encode(sha256(content), 'hex') = sha256)
);
ALTER TABLE stored_files ALTER COLUMN content SET STORAGE EXTERNAL;

CREATE FUNCTION stored_files_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Зачуваните датотеки не се менуваат ни бришат (%).', TG_OP USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER stored_files_no_change BEFORE UPDATE OR DELETE ON stored_files
  FOR EACH ROW EXECUTE FUNCTION stored_files_immutable();
CREATE TRIGGER stored_files_no_truncate BEFORE TRUNCATE ON stored_files
  FOR EACH STATEMENT EXECUTE FUNCTION stored_files_immutable();

-- ---------------------------------------------------------------- документи
CREATE SEQUENCE document_public_seq;

CREATE TABLE documents (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  public_id     text NOT NULL UNIQUE
                DEFAULT ('ILS-D-' || lpad(nextval('document_public_seq')::text, 6, '0')),
  original_code text CHECK (original_code IS NULL OR btrim(original_code) <> ''),
  title         text NOT NULL CHECK (btrim(title) <> ''),
  doc_type      text,
  standard      text CHECK (standard IN ('ifs', 'globalgap', 'both')),
  owner_user_id bigint REFERENCES users(id),
  review_months integer NOT NULL DEFAULT 12 CHECK (review_months BETWEEN 1 AND 60),
  status        text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'withdrawn')),
  withdrawn_reason text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  created_by    bigint REFERENCES users(id),
  CHECK ((status = 'withdrawn') = (withdrawn_reason IS NOT NULL))
);
-- Ист код не смее да имаат два активни документи.
CREATE UNIQUE INDEX documents_code_uq ON documents (upper(original_code))
  WHERE status = 'active' AND original_code IS NOT NULL;

CREATE TABLE document_versions (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id     bigint NOT NULL REFERENCES documents(id),
  version_label   text NOT NULL CHECK (btrim(version_label) <> ''),
  status          text NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'in_approval', 'approved', 'active', 'superseded', 'withdrawn', 'cancelled')),
  change_type     text NOT NULL
                  CHECK (change_type IN ('initial', 'content', 'formal_revision', 'replacement')),
  change_summary  text,
  submitted_at    timestamptz,
  submitted_by    bigint REFERENCES users(id),
  review_comment  text,
  approved_on     date,
  approved_by     bigint REFERENCES users(id),
  effective_from  date,
  effective_to    date,
  review_due      date,
  created_at      timestamptz NOT NULL DEFAULT now(),
  created_by      bigint REFERENCES users(id),
  UNIQUE (document_id, version_label),
  CHECK (status NOT IN ('approved', 'active', 'superseded') OR (approved_by IS NOT NULL AND approved_on IS NOT NULL)),
  CHECK (status <> 'active' OR effective_from IS NOT NULL),
  CHECK (effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from)
);
-- Најмногу една активна верзија по документ.
CREATE UNIQUE INDEX document_versions_one_active ON document_versions (document_id) WHERE status = 'active';
-- Најмногу една верзија во подготовка (нацрт или на одобрување) по документ.
CREATE UNIQUE INDEX document_versions_one_open ON document_versions (document_id)
  WHERE status IN ('draft', 'in_approval');

-- Историјата не се брише, а статусот се менува само по дозволен пат.
CREATE FUNCTION document_versions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Верзија на документ не се брише; може да се откаже или повлече.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.status IN ('superseded', 'withdrawn', 'cancelled') THEN
    RAISE EXCEPTION 'Верзијата е затворена (%) и не се менува.', OLD.status USING ERRCODE = 'P0001';
  END IF;
  IF NEW.status <> OLD.status AND NOT (
       (OLD.status = 'draft'       AND NEW.status IN ('in_approval', 'cancelled')) OR
       (OLD.status = 'in_approval' AND NEW.status IN ('draft', 'approved')) OR
       (OLD.status = 'approved'    AND NEW.status = 'active') OR
       (OLD.status = 'active'      AND NEW.status IN ('superseded', 'withdrawn'))) THEN
    RAISE EXCEPTION 'Не е дозволена промена на статус од % во %.', OLD.status, NEW.status USING ERRCODE = 'P0001';
  END IF;
  IF OLD.status NOT IN ('draft') AND (NEW.version_label <> OLD.version_label OR NEW.document_id <> OLD.document_id
       OR NEW.change_type <> OLD.change_type) THEN
    RAISE EXCEPTION 'Ознаката и видот на верзијата се менуваат само додека е нацрт.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER document_versions_guard BEFORE UPDATE OR DELETE ON document_versions
  FOR EACH ROW EXECUTE FUNCTION document_versions_guard();

CREATE FUNCTION documents_no_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Документ не се брише; може да се повлече.' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER documents_no_delete BEFORE DELETE ON documents
  FOR EACH ROW EXECUTE FUNCTION documents_no_delete();

-- Датотеката во Drive за секоја верзија и нејзината замрзната копија.
CREATE TABLE document_files (
  id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_version_id  bigint NOT NULL REFERENCES document_versions(id),
  drive_file_id        text NOT NULL,
  file_name            text,
  mime_type            text,
  drive_revision_id    text,
  md5                  text,
  drive_modified_at    timestamptz,
  web_view_link        text,
  path_snapshot        text,
  frozen_pdf_sha256    text REFERENCES stored_files(sha256),
  frozen_source_sha256 text REFERENCES stored_files(sha256),
  frozen_at            timestamptz,
  freeze_error         text,
  linked_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (document_version_id, drive_file_id),
  CHECK ((frozen_at IS NULL) = (frozen_pdf_sha256 IS NULL AND frozen_source_sha256 IS NULL))
);
CREATE INDEX document_files_drive_idx ON document_files (drive_file_id);
CREATE TRIGGER document_files_no_delete BEFORE DELETE ON document_files
  FOR EACH ROW EXECUTE FUNCTION documents_no_delete();

-- Врската со верзијата не се менува, а замрзнатата копија и отпечатокот на
-- содржината (md5, ревизија, време на измена) се фиксни штом копијата е зачувана.
CREATE FUNCTION document_files_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.document_version_id <> OLD.document_version_id OR NEW.drive_file_id <> OLD.drive_file_id THEN
    RAISE EXCEPTION 'Датотеката не може да се префрли на друга верзија.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.frozen_at IS NOT NULL AND (
       NEW.frozen_at IS DISTINCT FROM OLD.frozen_at
       OR NEW.frozen_pdf_sha256 IS DISTINCT FROM OLD.frozen_pdf_sha256
       OR NEW.frozen_source_sha256 IS DISTINCT FROM OLD.frozen_source_sha256
       OR NEW.md5 IS DISTINCT FROM OLD.md5
       OR NEW.drive_revision_id IS DISTINCT FROM OLD.drive_revision_id
       OR NEW.drive_modified_at IS DISTINCT FROM OLD.drive_modified_at) THEN
    RAISE EXCEPTION 'Замрзнатата копија е зачувана и не се менува.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER document_files_guard BEFORE UPDATE ON document_files
  FOR EACH ROW EXECUTE FUNCTION document_files_guard();

-- Потекло: од кој ред во Master Mapping и од кој потврден Discovery е преземен документот.
CREATE TABLE master_mapping_entries (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id     bigint NOT NULL UNIQUE REFERENCES documents(id),
  discovery_run_id bigint REFERENCES discovery_runs(id),
  sheet_title     text NOT NULL,
  sheet_row       integer NOT NULL,
  match_status    text NOT NULL,
  confirmed_by    bigint NOT NULL REFERENCES users(id),
  confirmed_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (discovery_run_id, sheet_title, sheet_row)
);

-- Активирање: старата активна верзија станува „заменета“ во истата трансакција.
CREATE FUNCTION activate_document_version(p_version bigint, p_effective date)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
  v document_versions;
  months integer;
  old_id bigint;
BEGIN
  SELECT * INTO v FROM document_versions WHERE id = p_version FOR UPDATE;
  IF v.id IS NULL THEN
    RAISE EXCEPTION 'Верзијата % не постои.', p_version USING ERRCODE = 'P0001';
  END IF;
  IF v.status <> 'approved' THEN
    RAISE EXCEPTION 'Само одобрена верзија може да стане активна (сега: %).', v.status USING ERRCODE = 'P0001';
  END IF;
  SELECT review_months INTO months FROM documents WHERE id = v.document_id;
  UPDATE document_versions
     SET status = 'superseded', effective_to = GREATEST(effective_from, p_effective - 1)
   WHERE document_id = v.document_id AND status = 'active'
  RETURNING id INTO old_id;
  UPDATE document_versions
     SET status = 'active', effective_from = p_effective,
         review_due = (p_effective + make_interval(months => months))::date
   WHERE id = p_version;
  RETURN old_id;
END $$;

-- Master Mapping: само активните документи, со важечката верзија и датотека.
CREATE VIEW v_master_mapping AS
SELECT d.id AS document_id, d.public_id, d.original_code, d.title, d.doc_type, d.standard,
       v.id AS document_version_id, v.version_label, v.effective_from, v.approved_on, v.review_due,
       f.drive_file_id, f.web_view_link, f.file_name, f.frozen_at
  FROM documents d
  JOIN document_versions v ON v.document_id = d.id AND v.status = 'active'
  LEFT JOIN LATERAL (
       SELECT drive_file_id, web_view_link, file_name, frozen_at FROM document_files
        WHERE document_version_id = v.id ORDER BY linked_at DESC LIMIT 1) f ON true
 WHERE d.status = 'active';

-- Архива А: заменети и повлечени верзии, со замрзнатите копии.
CREATE VIEW v_archive_superseded AS
SELECT d.id AS document_id, d.public_id, d.original_code, d.title, v.id AS document_version_id,
       v.version_label, v.status, v.effective_from, v.effective_to, v.change_type, v.change_summary,
       f.file_name, f.frozen_pdf_sha256, f.frozen_source_sha256, f.frozen_at
  FROM document_versions v
  JOIN documents d ON d.id = v.document_id
  LEFT JOIN LATERAL (
       SELECT file_name, frozen_pdf_sha256, frozen_source_sha256, frozen_at FROM document_files
        WHERE document_version_id = v.id ORDER BY linked_at DESC LIMIT 1) f ON true
 WHERE v.status IN ('superseded', 'withdrawn');
