-- ФАЗА 9: GlobalG.A.P. Шифрарник на парцели (Локација → Модул → Сектор → Подсектор),
-- го внесува Quality Manager еднаш (одговор 11). Записите остануваат во регистрите од Фаза 3;
-- парцелите не се бришат, само се деактивираат.
CREATE TABLE gg_plots (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  location    text,
  module      text,
  sector      text NOT NULL CHECK (btrim(sector) <> ''),
  subsector   text,
  active      boolean NOT NULL DEFAULT true,
  created_by  bigint REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX gg_plots_uq ON gg_plots (lower(btrim(coalesce(location, ''))), lower(btrim(coalesce(module, ''))),
                                             lower(btrim(sector)), lower(btrim(coalesce(subsector, ''))));

CREATE FUNCTION gg_plots_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND (NEW.location, NEW.module, NEW.sector, NEW.subsector)
                          IS NOT DISTINCT FROM (OLD.location, OLD.module, OLD.sector, OLD.subsector) THEN
    RETURN NEW;  -- дозволено е само активирање/деактивирање
  END IF;
  RAISE EXCEPTION 'Парцелите не се бришат ни преименуваат; деактивирајте ја и додадете нова.' USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER gg_plots_guard BEFORE UPDATE OR DELETE ON gg_plots FOR EACH ROW EXECUTE FUNCTION gg_plots_guard();
CREATE TRIGGER gg_plots_no_truncate BEFORE TRUNCATE ON gg_plots FOR EACH STATEMENT EXECUTE FUNCTION gg_plots_guard();
