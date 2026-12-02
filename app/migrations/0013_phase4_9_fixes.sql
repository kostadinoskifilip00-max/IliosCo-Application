-- Поправки по независниот преглед на фазите 4–9.

-- Задача откажана при деактивирање не смее да спречи нова задача на истиот ден по повторна потврда.
ALTER TABLE activity_tasks DROP CONSTRAINT activity_tasks_definition_id_due_on_key;
CREATE UNIQUE INDEX activity_tasks_one_per_day ON activity_tasks (definition_id, due_on) WHERE status <> 'cancelled';

-- Предлози без код (code_norm NULL) не смеат да се повторуваат при секое „Предложи“.
-- Евентуалните постоечки дупликати не се бришат (тригер): се преименуваат и непотврдените се деактивираат.
WITH d AS (
  SELECT id, row_number() OVER (PARTITION BY standard, source, coalesce(code_norm, ''), level, title
                                ORDER BY is_active DESC, id) AS rn
    FROM activity_definitions
), u AS (
  UPDATE activity_definitions a
     SET title = a.title || ' (дупликат #' || a.id || ')',
         deactivated_at = coalesce(a.deactivated_at, CASE WHEN NOT a.is_active THEN now() END)
    FROM d WHERE d.id = a.id AND d.rn > 1
  RETURNING a.id
)
INSERT INTO audit_log (actor_label, action, entity_type, summary, after_data)
SELECT 'систем (миграција 0013)', 'activity.proposed', 'activity_definitions',
       'Означени дупликати на предлози без код: ' || count(*), jsonb_build_object('ids', jsonb_agg(id))
  FROM u HAVING count(*) > 0;

ALTER TABLE activity_definitions DROP CONSTRAINT activity_definitions_standard_source_code_norm_level_title_key;
CREATE UNIQUE INDEX activity_definitions_unique
  ON activity_definitions (standard, source, coalesce(code_norm, ''), level, title);
