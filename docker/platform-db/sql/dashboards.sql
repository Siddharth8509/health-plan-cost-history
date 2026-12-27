-- What the dashboards need: plain names for everything the jobs record, and the business figures.
-- Runs when the database is created and again at every ".\run.cmd up", so it has to give the same result twice.
SET client_min_messages TO warning;
SET search_path TO ops;

-- Jobs write short technical names. People read these.
CREATE TABLE IF NOT EXISTS label (
    kind        text NOT NULL,            -- pipeline, step, table, check, state
    name        text NOT NULL,            -- as the jobs write it
    label       text NOT NULL,            -- as people read it
    explanation text NOT NULL DEFAULT '',
    sort_order  integer NOT NULL DEFAULT 100,
    PRIMARY KEY (kind, name)
);

-- Totals for the dashboards, copied from the report mrt_business_figures after each build. No personal data.
CREATE TABLE IF NOT EXISTS business_figure (
    topic        text NOT NULL,           -- which question the figure answers, see dbt/models/marts/_marts.yml
    plan_year    integer NOT NULL,
    day          date,
    company      text,
    item         text NOT NULL,
    sort_order   integer NOT NULL,
    value        double precision NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS business_figure_topic ON business_figure (topic, plan_year);

GRANT SELECT ON label, business_figure TO reader;

BEGIN;
DELETE FROM label;
INSERT INTO label (kind, name, label, explanation, sort_order) VALUES
-- The pipelines. The DAG and the jobs inside it sometimes use different names for the same thing.
('pipeline', 'hr_history',          'HR data',                  'Employees, families, companies and enrollments from the HR system. Every hour.', 1),
('pipeline', 'plan_feed',           'Health plans and prices',  'What insurers sell, where, and for how much. Every night.', 2),
('pipeline', 'recommendations',     'Plan recommendations',     'The five best plans for each household. After every change in the two above, and every night.', 3),
('pipeline', 'reports',             'Reports',                  'The enrollment report and the allowance report. After every change in the recommendations, and every night.', 4),
('pipeline', 'dbt_reports',         'Reports',                  'The enrollment report and the allowance report. After every change in the recommendations, and every night.', 4),
('pipeline', 'quality',             'Accuracy check',           'Compares every record with the HR system. Every morning.', 5),
('pipeline', 'data_quality',        'Accuracy check',           'Compares every record with the HR system. Every morning.', 5),
('pipeline', 'maintenance',         'Weekly clean-up',          'Removes old copies and joins small files. Every Sunday.', 6),
('pipeline', 'iceberg_maintenance', 'Weekly clean-up',          'Removes old copies and joins small files. Every Sunday.', 6),
('pipeline', 'load_history',        'First load',               'Loads everything since October 2025. Once.', 7),
-- The steps, in the order the data takes.
('step', 'landing',     'Received',                'The files as they arrive.', 1),
('step', 'bronze',      'Raw copy',                'Everything we received, unchanged.', 2),
('step', 'silver',      'Full history',            'Every version of every record, with the time it was true.', 3),
('step', 'check',       'Checked',                 'Rules the data has to obey before anybody uses it.', 4),
('step', 'gold',        'Current data',            'One row per record, as it is now.', 5),
('step', 'serving',     'Sent to the HR system',   'Shown to employees while they choose a plan.', 6),
('step', 'dbt',         'Built and tested',        'Reports are only replaced if every test passes.', 7),
('step', 'maintenance', 'Cleaned up',              'Old copies removed.', 8),
('step', 'dag',         'Whole run',               'From the first step to the last.', 9),
-- What the HR system knows.
('table', 'employee',                   'Employees',                    'Name, address, pay and class.', 1),
('table', 'dependent',                  'Family members',               'Spouses, partners and children.', 2),
('table', 'employer',                   'Companies',                    'The employers who offer an allowance.', 3),
('table', 'employer_contacts',          'Company contacts',             'Who we talk to at each company.', 4),
('table', 'sub_entity',                 'Company locations',            'Offices and branches.', 5),
('table', 'sub_entity_2',               'Departments',                  'Teams inside a location.', 6),
('table', 'class_definition',           'Employee classes',             'Full-time, part-time and so on, each with its own allowance.', 7),
('table', 'class_definition_item',      'Rules for classes',            'Who belongs to which class.', 8),
('table', 'allowance_model',            'Allowance plans',              'What a company pays towards health insurance.', 9),
('table', 'allowance_model_item',       'Allowance amounts',            'By class, age and family.', 10),
('table', 'open_enrollment_period',     'Enrollment windows',           'When a company''s employees may choose.', 11),
('table', 'onboarding_period',          'Enrollments',                  'One per employee and plan year.', 12),
('table', 'qualifying_life_event',      'Life events',                  'Marriage, birth or a move opens a new enrollment.', 13),
('table', 'benefit',                    'Chosen plans',                 'Which plan, at what price, from when.', 14),
('table', 'insured',                    'People covered',               'Who is on each plan.', 15),
('table', 'benefit_to_insured',         'Who is on which plan',         'Connects people and plans.', 16),
('table', 'carrier_application',        'Insurer applications',         'Sent to the insurer after the choice.', 17),
('table', 'shopping_preference',        'Preferences',                  'What matters to a household when it chooses.', 18),
('table', 'shopping_preference_option', 'Possible preferences',         'The answers people can pick from.', 19),
('table', 'drug_preference',            'Medicines they need',          '', 20),
('table', 'provider_preference',        'Doctors they want',            '', 21),
('table', 'eligibility_history',        'Changes in eligibility',       'When somebody started or stopped qualifying.', 22),
('table', 'leave_of_absence',           'Leaves of absence',            '', 23),
('table', 'employee_change_log',        'Employee change log',          'Kept by the HR system itself. We compare our history with it.', 24),
('table', 'enrollment_activity_log',    'Enrollment log',               'Who did what during an enrollment.', 25),
('table', 'user',                       'User accounts',                '', 26),
('table', 'agency',                     'Broker agencies',              '', 27),
('table', 'agent',                      'Brokers',                      '', 28),
-- What the insurers send.
('table', 'cdc_plans',                      'Plans from insurers',            '', 40),
('table', 'cdc_pricings',                   'Prices from insurers',           '', 41),
('table', 'cdc_issuers',                    'Insurers',                       '', 42),
('table', 'cdc_counties',                   'Counties',                       '', 43),
('table', 'cdc_zip_counties',               'ZIP codes per county',           '', 44),
('table', 'cdc_rating_areas',               'Price regions',                  '', 45),
('table', 'cdc_service_areas',              'Areas insurers serve',           '', 46),
('table', 'cdc_plan_counties',              'Counties per plan',              '', 47),
('table', 'cdc_service_area_zip_counties',  'ZIP codes per service area',     '', 48),
('table', 'plan_files',                     'Files from the insurers',        'One delivery is checked as a whole before anything in it is used.', 49),
-- What we make of it.
('table', 'dim_plans',                  'Plans, cleaned',               '', 50),
('table', 'plan_benefit_design',        'What plans pay for',           '', 51),
('table', 'plan_pricing_detailed',      'Prices by age and region',     '', 52),
('table', 'medical_plans',              'Plans on sale',                '', 53),
('table', 'plan_benefits_standardized', 'What plans pay for, comparable', '', 54),
('table', 'plan_pricing_zip',           'Prices by ZIP code',           '', 55),
('table', 'expected_oop',               'Expected cost of care',        'What each kind of household would pay in a year with each plan.', 56),
('table', 'plan_recommendations',       'Recommended plans',            'The five best plans for each household.', 57),
('table', 'freshness',                  'Is the input up to date?',     '', 60),
('table', 'build',                      'Reports built and tested',     '', 61),
('table', 'snapshot',                   'Plan changes remembered',      'So a report can say what a plan promised on the day it was chosen.', 62),
('table', 'business_figure',            'Figures for the dashboards',   'Totals only, no personal data.', 63),
('table', 'run_log',                    'Old entries in this log',      '', 64),
-- The checks, each as the sentence that is true when it passes.
('check', 'source_vs_gold',     'Our copy equals the HR system',              'Every row and every column, once a day.', 1),
('check', 'history_vs_app_log', 'Our history equals the HR system''s own log', 'The HR system keeps a log of its own. Both must agree.', 2),
('check', 'scd2_valid',         'No gaps or overlaps in the history',         'At any moment there is exactly one true version of a record.', 3),
('check', 'plan_counts',        'No health plans went missing',               'A delivery with far fewer plans than the last one, or with a plan that has no price, is stopped.', 4),
('check', 'delivery_complete',  'Every delivery is complete',                 'A file that is missing or cut off is refused as a whole.', 5),
('check', 'known_columns',      'We know every column of the HR system',      'A new column is loaded at once. Then somebody has to look at it.', 6);
INSERT INTO label (kind, name, label)
SELECT 'state', code, name FROM (VALUES
    ('AL', 'Alabama'), ('AK', 'Alaska'), ('AZ', 'Arizona'), ('AR', 'Arkansas'), ('CA', 'California'),
    ('CO', 'Colorado'), ('CT', 'Connecticut'), ('DE', 'Delaware'), ('DC', 'District of Columbia'), ('FL', 'Florida'),
    ('GA', 'Georgia'), ('HI', 'Hawaii'), ('ID', 'Idaho'), ('IL', 'Illinois'), ('IN', 'Indiana'),
    ('IA', 'Iowa'), ('KS', 'Kansas'), ('KY', 'Kentucky'), ('LA', 'Louisiana'), ('ME', 'Maine'),
    ('MD', 'Maryland'), ('MA', 'Massachusetts'), ('MI', 'Michigan'), ('MN', 'Minnesota'), ('MS', 'Mississippi'),
    ('MO', 'Missouri'), ('MT', 'Montana'), ('NE', 'Nebraska'), ('NV', 'Nevada'), ('NH', 'New Hampshire'),
    ('NJ', 'New Jersey'), ('NM', 'New Mexico'), ('NY', 'New York'), ('NC', 'North Carolina'), ('ND', 'North Dakota'),
    ('OH', 'Ohio'), ('OK', 'Oklahoma'), ('OR', 'Oregon'), ('PA', 'Pennsylvania'), ('RI', 'Rhode Island'),
    ('SC', 'South Carolina'), ('SD', 'South Dakota'), ('TN', 'Tennessee'), ('TX', 'Texas'), ('UT', 'Utah'),
    ('VT', 'Vermont'), ('VA', 'Virginia'), ('WA', 'Washington'), ('WV', 'West Virginia'), ('WI', 'Wisconsin'),
    ('WY', 'Wyoming')
) AS states (code, name);
COMMIT;
