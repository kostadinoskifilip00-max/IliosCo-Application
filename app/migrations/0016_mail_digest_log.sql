-- Дневен преглед по е-пошта: ознака по корисник и ден. Неуспешното праќање нема ознака,
-- па следното пуштање истиот ден повторно се обидува; успешното не се праќа двапати.
CREATE TABLE mail_digest_log (
  user_id bigint NOT NULL REFERENCES users(id),
  sent_on date NOT NULL,
  sent_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, sent_on)
);
