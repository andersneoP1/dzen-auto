CREATE TABLE traffic (
 article_id INTEGER NOT NULL REFERENCES publications(article_id),
 day TEXT NOT NULL CHECK(day=date(day)),
 metric TEXT NOT NULL CHECK(metric IN ('clicks','visits','conversions','leads')),
 value INTEGER NOT NULL CHECK(value>=0 AND typeof(value)='integer'),
 origin TEXT NOT NULL,
 imported INTEGER NOT NULL,
 PRIMARY KEY(article_id,day,metric)
);
CREATE INDEX traffic_day ON traffic(day);
CREATE TABLE plan_bias (
 category TEXT PRIMARY KEY,
 boost INTEGER NOT NULL CHECK(boost BETWEEN -2 AND 2),
 sample INTEGER NOT NULL,
 visits INTEGER NOT NULL,
 conversions INTEGER NOT NULL,
 as_of TEXT NOT NULL
);
CREATE TABLE meter_requests (
 id INTEGER PRIMARY KEY,
 started INTEGER NOT NULL,
 result TEXT NOT NULL DEFAULT 'reserved',
 pause INTEGER NOT NULL DEFAULT 0
);
ALTER TABLE control ADD COLUMN adaptive INTEGER NOT NULL DEFAULT 1 CHECK(adaptive IN (0,1));
