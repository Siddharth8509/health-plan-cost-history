-- HR application database: 28 tables in schema "app".
--
-- This is the system of record that pipeline 1 captures. Table and column names, types,
-- allowed values, keys and indexes follow the reference application.
-- Dates such as date_of_birth are text in the form YYYY-MM-DD, as in the original;
-- the dbt staging layer is where they become real dates. All timestamps are UTC.

CREATE SCHEMA IF NOT EXISTS app;
CREATE SCHEMA IF NOT EXISTS serving;
SET search_path TO app;

-- ---------------------------------------------------------------------------
-- Allowed values
-- ---------------------------------------------------------------------------
CREATE TYPE access_level AS ENUM ('STANDARD', 'ACCOUNT_MANAGEMENT', 'ADMIN');
CREATE TYPE agency_type AS ENUM ('PRODUCER', 'ENROLLMENT_TEAM', 'PARTNER');
CREATE TYPE anticipated_care_level AS ENUM ('ESSENTIAL', 'MODERATE', 'ABOVE_AVERAGE', 'EXTENSIVE');
CREATE TYPE application_provider AS ENUM ('ENROLL_CONNECT', 'DEEPLINK');
CREATE TYPE application_status AS ENUM (
    'PENDING_CREATE', 'LINK_GENERATED', 'DRAFT', 'PENDING_EFFECTUATION', 'EFFECTUATED',
    'SUBMISSION_FAILED', 'PENDING_CANCELLATION', 'CANCELLED', 'TERMINATED');
CREATE TYPE application_submission_method AS ENUM (
    'MANUAL', 'PDF', 'BULK_CSV', 'SELF_ENROLLED', 'DEEPLINK', 'ENROLL_CONNECT');
CREATE TYPE auto_pay_status AS ENUM (
    'NOT_SET_UP_BY_EMPLOYEE', 'NOT_SET_UP_BY_AGENT', 'SET_UP_BY_EMPLOYEE', 'SET_UP_BY_AGENT');
CREATE TYPE benefit_status AS ENUM (
    'IN_CART', 'AWAITING_MEDICAL', 'READY_TO_APPLY', 'AWAITING_EMPLOYEE', 'CARRIER_APPLICATION_SENT',
    'AWAITING_PAYMENT', 'ENROLLMENT_CONFIRMED', 'ACTIVE', 'ENDED');
CREATE TYPE benefit_type AS ENUM (
    'MAJOR_MEDICAL', 'SUPPLEMENTAL_ACCIDENT', 'SUPPLEMENTAL_ACCIDENTAL_DEATH_AND_DISMEMBERMENT',
    'SUPPLEMENTAL_COMBINED_DENTAL_VISION', 'SUPPLEMENTAL_CRITICAL_ILLNESS', 'SUPPLEMENTAL_DENTAL',
    'SUPPLEMENTAL_FLEXIBLE_SPENDING_ACCOUNT', 'SUPPLEMENTAL_HOSPITAL', 'SUPPLEMENTAL_LIFE',
    'SUPPLEMENTAL_OTHER', 'SUPPLEMENTAL_VISION');
CREATE TYPE business_entity_type AS ENUM (
    'C_CORPORATION', 'S_CORPORATION', 'NON_PROFIT_ORGANIZATION', 'PARTNERSHIP',
    'LIMITED_LIABILITY_CORPORATION', 'LIMITED_LIABILITY_PARTNERSHIP', 'SOLE_PROPRIETORSHIP',
    'UNION', 'GOVERNMENT_AGENCY', 'OTHER');
CREATE TYPE carrier_payment_method AS ENUM ('ACH', 'CARD');
CREATE TYPE citizenship_status AS ENUM ('US_CITIZEN', 'RESIDENT_ALIEN', 'OTHER');
CREATE TYPE contact_type AS ENUM ('LEGAL', 'HR', 'FINANCE', 'ONBOARDING');
CREATE TYPE county_resolution_source AS ENUM (
    'US_CENSUS', 'GEOCODER', 'DB_AUTO', 'DB_USER', 'MANUAL_OVERRIDE');
CREATE TYPE employer_signup_status AS ENUM (
    'PROSPECT', 'DRAFT', 'WAITING_FOR_EMPLOYER', 'NEEDS_REVIEW', 'IN_SETUP', 'ACTIVE');
CREATE TYPE employment_type AS ENUM ('FULL_TIME', 'PART_TIME');
CREATE TYPE enrollment_activity AS ENUM (
    'SUBMITTED', 'WAIVED', 'WAIVER_UPDATE', 'RESET', 'APPLICATION_SENT', 'ENROLLMENT_CONFIRMED',
    'ENROLLMENT_DETAILS_UPDATE', 'PREMIUM_ADJUSTMENT', 'ELECTION_DETAILS_UPDATE', 'APPLICATION_REVERTED',
    'ENROLLMENT_CONFIRMATION_REVERTED', 'EFFECTIVE_FROM_UPDATE', 'EFFECTIVE_UNTIL_UPDATE',
    'EMPLOYEE_MONTHLY_CONTRIBUTION_UPDATE', 'EMPLOYER_MONTHLY_CONTRIBUTION_UPDATE',
    'SELF_PAY_AMOUNT_UPDATE', 'PREMIUM_UPDATE', 'ENROLLMENT_CREATED', 'ENROLLMENT_TEAM_ASSIGNED',
    'ENROLLMENT_AGENT_ASSIGNED', 'ENROLLMENT_TAGS_APPLIED', 'ENROLLMENT_TAGS_REMOVED',
    'COVERED_MEMBERS_UPDATE', 'BENEFIT_REMOVED', 'INITIAL_PREMIUM_PAYMENT_COMPLETED',
    'ENROLLMENT_CALL_LOGGED', 'INITIAL_PREMIUM_PAYMENT_STATUS_UPDATE', 'AUTO_PAY_STATUS_UPDATE',
    'MONTHLY_AUTO_PAY_DATE_UPDATE', 'ALLOWANCE_UPDATE', 'CARRIER_APPLICATION_DETAILS_UPDATE',
    'ELECTION_WINDOW_EXTENDED');
CREATE TYPE enrollment_tag AS ENUM (
    'PENDING_CARRIER', 'PENDING_EMPLOYEE', 'PENDING_EMPLOYER', 'PENDING_AGENT', 'SUBMIT_FAILED',
    'ADDRESS_ISSUE', 'PM_IN_HANDLING', 'READY_TO_SUBMIT', 'AOR_NEEDED', 'HSA_INSURANCE',
    'HOLD_APPLICATION', 'FUNDING_HOLD', 'EMPLOYEE_UNRESPONSIVE', 'CONFIRMATION_FAILURE',
    'CONFIRMATION_MISMATCH', 'SPLIT_ENROLLMENT');
CREATE TYPE family_unit AS ENUM ('EMPLOYEE_ONLY', 'EMPLOYEE_SPOUSE', 'EMPLOYEE_CHILD', 'FAMILY');
CREATE TYPE gender AS ENUM ('MALE', 'FEMALE');
CREATE TYPE initial_premium_payment_status AS ENUM (
    'COMPLETED_BY_EMPLOYEE', 'COMPLETED_BY_AGENT', 'NOT_SET_UP_BY_EMPLOYEE', 'NOT_SET_UP_BY_AGENT',
    'SET_UP_BY_EMPLOYEE', 'SET_UP_BY_AGENT');
CREATE TYPE insured_subtype AS ENUM ('SPOUSE', 'DOMESTIC_PARTNER', 'CHILD', 'OTHER_DEPENDENT');
CREATE TYPE insured_type AS ENUM ('EMPLOYEE', 'SPOUSE_OR_DOMESTIC_PARTNER', 'CHILD_OR_OTHER_DEPENDENT');
CREATE TYPE marital_status AS ENUM ('SINGLE', 'MARRIED', 'IN_DOMESTIC_PARTNERSHIP');
CREATE TYPE oep_payment_method AS ENUM ('SELF_PAY', 'PLATFORM_PAY');
CREATE TYPE onboarding_period_type AS ENUM ('SHOPPING', 'REPORTING');
CREATE TYPE payment_by AS ENUM ('EMPLOYER', 'EMPLOYEE');
CREATE TYPE payment_status AS ENUM (
    'UNPAID_BINDER', 'PAID_BINDER', 'PAID', 'PAST_DUE', 'CANCELLED', 'TERMINATED');
CREATE TYPE payroll_cycle AS ENUM (
    'WEEKLY', 'WEEKLY_DEDUCTIONS', 'BIWEEKLY', 'BIWEEKLY_DEDUCTIONS', 'MONTHLY', 'SEMI_MONTHLY');
CREATE TYPE performer_type AS ENUM ('USER', 'SYSTEM', 'HR_SYNC');
CREATE TYPE plan_market AS ENUM ('OFF_EXCHANGE', 'ON_EXCHANGE', 'BOTH_MARKETS');
CREATE TYPE policy_status AS ENUM (
    'DRAFT', 'PENDING_EFFECTUATION', 'EFFECTUATED', 'SUBMISSION_FAILED', 'CANCELLED', 'TERMINATED',
    'SEP_DOCS_REQUIRED', 'SEP_DOCS_UNDER_REVIEW');
CREATE TYPE policy_type AS ENUM ('MEDICARE', 'IFP', 'MEDICARE_IFP');
CREATE TYPE qualifying_life_event_type AS ENUM (
    'MARRIED', 'DIVORCED', 'NEW_DEPENDENT', 'DEATH_IN_FAMILY', 'RELOCATION', 'ELIGIBILITY', 'OTHER');
CREATE TYPE self_enroll_type AS ENUM ('SELF_ENROLL', 'NOT_SELF_ENROLL', 'UNKNOWN');
CREATE TYPE self_report_type AS ENUM ('NEW_ENTRY', 'CONFIRMED', 'UPDATED', 'NOT_APPLICABLE');
CREATE TYPE shopping_preference_type AS ENUM ('FINANCIAL_RISK_TOLERANCE');
CREATE TYPE submission_type AS ENUM (
    'BY_EMPLOYEE', 'BY_EMPLOYER_ADMIN', 'BY_AGENT', 'BY_OPERATOR', 'SELF_REPORTED', 'AUTOMATIC', 'NA');
CREATE TYPE tax_id_type AS ENUM ('EIN', 'ITIN');
CREATE TYPE us_state AS ENUM (
    'AL','AK','AZ','AR','CA','CO','CT','DC','DE','FL','GA','HI','ID','IL','IN','IA','KS','KY','LA','ME',
    'MD','MA','MI','MN','MS','MO','MT','NE','NV','NH','NJ','NM','NY','NC','ND','OH','OK','OR','PA','RI',
    'SC','SD','TN','TX','UT','VT','VA','WA','WV','WI','WY');
CREATE TYPE user_status AS ENUM ('PENDING_INVITATION', 'PENDING_LOGIN', 'ACTIVATED', 'NOT_ACTIVATED');
CREATE TYPE wage_type AS ENUM ('SALARY', 'HOURLY');
CREATE TYPE waiting_period AS ENUM ('NONE', 'THIRTY_DAYS', 'SIXTY_DAYS', 'NINETY_DAYS');

-- ---------------------------------------------------------------------------
-- People who log in, brokers and enrollment teams
-- ---------------------------------------------------------------------------
CREATE TABLE "user" (
    id                  uuid PRIMARY KEY,
    tenant_id           uuid NOT NULL,
    first_name          text,
    last_name           text,
    email               text NOT NULL UNIQUE,
    profile_picture_url text,
    phone_number        text,
    status              user_status NOT NULL,
    created_at          timestamptz(3) NOT NULL DEFAULT now(),
    updated_at          timestamptz(3) NOT NULL DEFAULT now()
);

CREATE TABLE agency (
    id                   uuid PRIMARY KEY,
    name                 text NOT NULL,
    legal_name           text,
    type                 agency_type NOT NULL,
    contact_email        text,
    notification_emails  text[],
    business_address     text,
    phone_number         text,
    npn                  text,
    main_agent_full_name text,
    main_agent_npn       text,
    logo_url             text,
    created_at           timestamptz(3) NOT NULL DEFAULT now(),
    updated_at           timestamptz(3) NOT NULL DEFAULT now()
);

CREATE TABLE agent (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      uuid NOT NULL UNIQUE REFERENCES "user" (id),
    first_name   text NOT NULL,
    last_name    text NOT NULL,
    access_level access_level NOT NULL,
    email        text NOT NULL,
    agency_id    uuid NOT NULL REFERENCES agency (id),
    created_at   timestamptz(3) NOT NULL DEFAULT now(),
    updated_at   timestamptz(3) NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Employers and their structure
-- ---------------------------------------------------------------------------
CREATE TABLE employer (
    id                                   uuid PRIMARY KEY,
    name                                 text NOT NULL,
    legal_name                           text,
    business_entity_type                 business_entity_type,
    address                              text,
    mailing_address                      text,
    zip_code                             text,
    state                                text,
    phone                                text,
    logo_url                             text,
    payroll_cycle                        payroll_cycle,
    hris_provider                        varchar(255),
    tax_id_type                          tax_id_type,
    tax_id                               text,
    waiting_period                       waiting_period,
    is_applicable_large_employer         boolean,
    signup_status                        employer_signup_status NOT NULL DEFAULT 'DRAFT',
    is_demo                              boolean NOT NULL DEFAULT false,
    is_payroll_sync_on                   boolean NOT NULL DEFAULT false,
    is_partners_hub_on                   boolean NOT NULL DEFAULT true,
    is_employment_sync_on                boolean NOT NULL DEFAULT false,
    prospect_transition_time             text,
    prospect_coverage_start_date         text,
    agreement_signed_date                text,
    created_at                           timestamptz(3) NOT NULL DEFAULT now(),
    updated_at                           timestamptz(3) NOT NULL DEFAULT now(),
    crm_record_id                        text,
    partner_agency_id                    uuid REFERENCES agency (id),
    producer_id                          uuid REFERENCES agency (id),
    cc_email_list                        text[],
    producer_agent_id                    uuid REFERENCES agent (id),
    csm_user_id                          uuid REFERENCES "user" (id),
    invitation_link                      text,
    consultation_link                    text,
    monthly_sep_deadline                 smallint,
    is_monthly_sep_deadline_end_of_month boolean NOT NULL DEFAULT false,
    estimated_employees                  integer,
    estimated_participation_rate         integer,
    naics_code                           text,
    website_url                          text,
    state_of_incorporation               us_state,
    years_in_business                    integer,
    enrollment_team_responsibilities     text
);

CREATE TABLE employer_contacts (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employer_id uuid NOT NULL REFERENCES employer (id),
    type        contact_type NOT NULL,
    first_name  text,
    last_name   text,
    phone       text,
    email       text,
    is_admin    boolean NOT NULL
);

CREATE TABLE sub_entity (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,
    employer_id uuid NOT NULL REFERENCES employer (id),
    UNIQUE (name, employer_id)
);

CREATE TABLE sub_entity_2 (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,
    employer_id uuid NOT NULL REFERENCES employer (id),
    UNIQUE (name, employer_id)
);

CREATE TABLE class_definition (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employer_id uuid NOT NULL REFERENCES employer (id),
    year        integer NOT NULL,
    created_at  timestamptz(3) NOT NULL DEFAULT now(),
    updated_at  timestamptz(3) NOT NULL DEFAULT now(),
    UNIQUE (id, employer_id),
    UNIQUE (employer_id, year)
);

CREATE TABLE class_definition_item (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    class_definition_id   uuid NOT NULL,
    employer_id           uuid NOT NULL,
    class_name            text NOT NULL,
    state                 us_state,
    rating_area           text,
    employment_type       employment_type,
    wage_type             wage_type,
    custom_class_category text,
    FOREIGN KEY (class_definition_id, employer_id) REFERENCES class_definition (id, employer_id),
    UNIQUE (class_definition_id, class_name)
);
CREATE INDEX ON class_definition_item (employer_id);

-- ---------------------------------------------------------------------------
-- Employees and their families
-- ---------------------------------------------------------------------------
CREATE TABLE employee (
    id                           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                      uuid NOT NULL UNIQUE REFERENCES "user" (id),
    employer_id                  uuid NOT NULL REFERENCES employer (id),
    sub_entity_id                uuid REFERENCES sub_entity (id),
    sub_entity_2_id              uuid REFERENCES sub_entity_2 (id),
    first_name                   text NOT NULL,
    last_name                    text NOT NULL,
    date_of_birth                text NOT NULL,
    id_from_employer             text,
    termination_date             text,
    termination_report_date      text,
    gender                       gender,
    address                      text,
    mailing_address              text,
    custom_class_category        text,
    is_address_manually_verified boolean DEFAULT false,
    state                        us_state,
    email                        text NOT NULL UNIQUE,
    personal_email               text,
    phone                        text,
    class                        text,
    fips_code                    text,
    zip_code                     text,
    rating_area                  text,
    locality                     text,
    street_name                  text,
    street_number                text,
    subpremise                   text,
    latitude                     double precision,
    longitude                    double precision,
    county_resolution_source     county_resolution_source,
    geocoded_fips_code           text,
    address_resolved_at          timestamptz(3),
    salary                       double precision,
    hire_date                    text,
    eligible_from                text,
    eligible_until               text,
    ssn                          text,
    wage_type                    wage_type,
    employment_type              employment_type,
    created_at                   timestamptz(3) NOT NULL DEFAULT now(),
    updated_at                   timestamptz(3) NOT NULL DEFAULT now(),
    is_pregnant                  boolean,
    is_smoker                    boolean,
    citizenship_status           citizenship_status,
    marital_status               marital_status,   -- added to the application on 2026-09-01
    UNIQUE (id, employer_id),
    UNIQUE (id, employer_id, user_id)
);
CREATE INDEX ON employee (employer_id);

CREATE TABLE dependent (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id              uuid NOT NULL,
    employer_id              uuid NOT NULL,
    first_name               text NOT NULL,
    last_name                text NOT NULL,
    gender                   gender,
    date_of_birth            text NOT NULL,
    is_pregnant              boolean,
    is_smoker                boolean,
    is_disabled              boolean NOT NULL DEFAULT false,
    ssn                      text,
    citizenship_status       citizenship_status,
    residential_address      text,
    zip_code                 text,
    fips_code                text,
    state                    us_state,
    rating_area              text,
    locality                 text,
    street_name              text,
    street_number            text,
    subpremise               text,
    latitude                 double precision,
    longitude                double precision,
    county_resolution_source county_resolution_source,
    geocoded_fips_code       text,
    address_resolved_at      timestamptz(3),
    type                     insured_type NOT NULL,
    sub_type                 insured_subtype,
    created_at               timestamptz(3) NOT NULL DEFAULT now(),
    updated_at               timestamptz(3) NOT NULL DEFAULT now(),
    FOREIGN KEY (employee_id, employer_id) REFERENCES employee (id, employer_id)
);
CREATE INDEX ON dependent (employee_id);
CREATE INDEX ON dependent (employer_id);

CREATE TABLE eligibility_history (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id    uuid NOT NULL,
    employer_id    uuid NOT NULL,
    eligible_from  text NOT NULL,
    eligible_until text NOT NULL,
    created_at     timestamptz(3) NOT NULL DEFAULT now(),
    updated_at     timestamptz(3) NOT NULL DEFAULT now(),
    FOREIGN KEY (employee_id, employer_id) REFERENCES employee (id, employer_id)
);
CREATE INDEX ON eligibility_history (employee_id);
CREATE INDEX ON eligibility_history (employer_id);

CREATE TABLE leave_of_absence (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    start_date  text NOT NULL,
    end_date    text NOT NULL,
    payment_by  payment_by,
    created_at  timestamptz(3) NOT NULL DEFAULT now(),
    updated_at  timestamptz(3) NOT NULL DEFAULT now(),
    employee_id uuid NOT NULL UNIQUE,
    employer_id uuid NOT NULL,
    FOREIGN KEY (employee_id, employer_id) REFERENCES employee (id, employer_id)
);
CREATE INDEX ON leave_of_absence (employer_id);

-- Written by the application itself. Independent evidence for checking our own history.
CREATE TABLE employee_change_log (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee_id              uuid NOT NULL,
    employer_id              uuid,
    residential_address      text,
    fips_code                text,
    county_resolution_source county_resolution_source,
    zip_code                 text,
    state                    us_state,
    rating_area              text,
    wage_type                wage_type,
    employment_type          employment_type,
    class                    text,
    custom_class_category    text,
    event_timestamp          timestamptz(3) NOT NULL,
    created_at               timestamptz(3) NOT NULL DEFAULT now()
);
CREATE INDEX ON employee_change_log (employee_id, event_timestamp DESC);
CREATE INDEX ON employee_change_log (employer_id);

-- ---------------------------------------------------------------------------
-- Allowances and enrollment windows
-- ---------------------------------------------------------------------------
CREATE TABLE open_enrollment_period (
    id                         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employer_id                uuid NOT NULL REFERENCES employer (id),
    effective_from             text NOT NULL,
    effective_until            text NOT NULL,
    onboarding_from            text NOT NULL,
    onboarding_until           text NOT NULL,
    payment_method             oep_payment_method,
    initial_draw_amount        double precision,
    initial_draw_date          text,
    reserve_amount             double precision,
    threshold_amount           double precision,
    is_aor_changed             boolean,
    is_domestic_partner_allowed boolean NOT NULL DEFAULT true,
    is_dental_enabled          boolean NOT NULL DEFAULT false,
    is_vision_enabled          boolean NOT NULL DEFAULT false,
    is_qme_enabled             boolean NOT NULL DEFAULT false,
    created_at                 timestamptz(3) NOT NULL DEFAULT now(),
    updated_at                 timestamptz(3) NOT NULL DEFAULT now(),
    UNIQUE (id, employer_id)
);
CREATE INDEX ON open_enrollment_period (employer_id);

CREATE TABLE allowance_model (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employer_id        uuid NOT NULL REFERENCES employer (id),
    year               integer NOT NULL,
    use_excess_stipend boolean NOT NULL,
    created_at         timestamptz(3) NOT NULL DEFAULT now(),
    updated_at         timestamptz(3) NOT NULL DEFAULT now(),
    UNIQUE (employer_id, year)
);

CREATE TABLE allowance_model_item (
    id                   varchar(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    employer_id          uuid NOT NULL REFERENCES employer (id),
    allowance_model_id   uuid NOT NULL REFERENCES allowance_model (id),
    age_from             integer NOT NULL,
    age_to               integer NOT NULL,
    stipend              integer NOT NULL,          -- whole dollars per month
    class                text NOT NULL,
    family_unit          family_unit NOT NULL,
    number_of_dependents integer,
    created_at           timestamptz(3) NOT NULL DEFAULT now(),
    updated_at           timestamptz(3) NOT NULL DEFAULT now()
);
CREATE INDEX ON allowance_model_item (allowance_model_id);

CREATE TABLE onboarding_period (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    type                  onboarding_period_type NOT NULL,
    employee_id           uuid NOT NULL,
    employer_id           uuid NOT NULL,
    enrollment_period_id  uuid NOT NULL REFERENCES open_enrollment_period (id),
    is_active             boolean NOT NULL,
    onboarding_from       text NOT NULL,
    onboarding_until      text NOT NULL,
    effective_from        text NOT NULL,
    effective_until       text NOT NULL,
    waived_at             timestamptz(3),
    allowance             integer,                  -- whole dollars per month
    is_special_enrollment boolean NOT NULL,
    is_waived             boolean NOT NULL DEFAULT false,
    waived_reason         text,
    last_user_login       timestamptz(3),
    created_at            timestamptz(3) NOT NULL DEFAULT now(),
    updated_at            timestamptz(3) NOT NULL DEFAULT now(),
    class                 text,
    enrollment_team_id    uuid REFERENCES agency (id),
    enrollment_tags       enrollment_tag[] DEFAULT '{}',
    FOREIGN KEY (employee_id, employer_id) REFERENCES employee (id, employer_id),
    UNIQUE (id, employer_id),
    UNIQUE (id, employee_id, employer_id)
);
CREATE INDEX ON onboarding_period (employee_id);
CREATE INDEX ON onboarding_period (enrollment_period_id, employee_id);
CREATE INDEX ON onboarding_period (employer_id);

CREATE TABLE qualifying_life_event (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    type                 qualifying_life_event_type NOT NULL,
    onboarding_period_id uuid NOT NULL UNIQUE,
    employee_id          uuid NOT NULL,
    employer_id          uuid NOT NULL,
    other_reason         text,
    occurred_on          text NOT NULL,
    created_at           timestamptz(3) NOT NULL DEFAULT now(),
    updated_at           timestamptz(3) NOT NULL DEFAULT now(),
    FOREIGN KEY (onboarding_period_id, employee_id, employer_id)
        REFERENCES onboarding_period (id, employee_id, employer_id)
);
CREATE INDEX ON qualifying_life_event (employee_id);
CREATE INDEX ON qualifying_life_event (employer_id);

-- ---------------------------------------------------------------------------
-- Shopping: who is in the household and what they told us
-- ---------------------------------------------------------------------------
CREATE TABLE insured (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    type                     insured_type NOT NULL,
    first_name               text NOT NULL,
    last_name                text NOT NULL,
    date_of_birth            text NOT NULL,
    gender                   gender,
    residential_address      text,
    is_smoker                boolean NOT NULL,
    is_pregnant              boolean NOT NULL,
    is_disabled              boolean NOT NULL DEFAULT false,
    ssn                      text,
    created_at               timestamptz(3) NOT NULL DEFAULT now(),
    updated_at               timestamptz(3) NOT NULL DEFAULT now(),
    period_id                uuid NOT NULL,
    anticipated_care_level   anticipated_care_level,
    citizenship_status       citizenship_status,
    employment_type          employment_type,
    mailing_address          text,
    wage_type                wage_type,
    subtype                  insured_subtype,
    company_email            text,
    fips_code                text,
    personal_email           text,
    phone_number             text,
    rating_area              text,
    state                    us_state,
    zip_code                 text,
    locality                 text,
    street_name              text,
    street_number            text,
    subpremise               text,
    latitude                 double precision,
    longitude                double precision,
    county_resolution_source county_resolution_source,
    geocoded_fips_code       text,
    address_resolved_at      timestamptz(3),
    custom_class_category    text,
    marital_status           marital_status,
    employer_id              uuid NOT NULL,
    employee_id              uuid NOT NULL,
    dependent_id             uuid REFERENCES dependent (id),
    FOREIGN KEY (period_id, employee_id, employer_id)
        REFERENCES onboarding_period (id, employee_id, employer_id),
    UNIQUE (period_id, dependent_id)
);
CREATE INDEX ON insured (period_id);
CREATE INDEX ON insured (employee_id);
CREATE INDEX ON insured (employer_id);
CREATE INDEX ON insured (dependent_id);

CREATE TABLE shopping_preference_option (
    type          shopping_preference_type NOT NULL,
    version       text NOT NULL,
    value         text NOT NULL,
    label         text NOT NULL,
    display_order integer NOT NULL,
    PRIMARY KEY (type, version, value)
);

CREATE TABLE shopping_preference (
    onboarding_period_id uuid NOT NULL,
    employee_id          uuid NOT NULL,
    employer_id          uuid NOT NULL,
    type                 shopping_preference_type NOT NULL,
    version              text NOT NULL,
    value                text NOT NULL,
    created_at           timestamptz(3) NOT NULL DEFAULT now(),
    updated_at           timestamptz(3) NOT NULL DEFAULT now(),
    PRIMARY KEY (onboarding_period_id, type),
    FOREIGN KEY (type, version, value) REFERENCES shopping_preference_option (type, version, value),
    FOREIGN KEY (onboarding_period_id, employee_id, employer_id)
        REFERENCES onboarding_period (id, employee_id, employer_id)
);

CREATE TABLE drug_preference (
    external_id          varchar(255) NOT NULL,
    med_id               integer NOT NULL,
    rx_cui_id            text,
    name                 text NOT NULL,
    onboarding_period_id uuid NOT NULL,
    employee_id          uuid NOT NULL,
    employer_id          uuid NOT NULL,
    created_at           timestamptz(3) NOT NULL DEFAULT now(),
    updated_at           timestamptz(3) NOT NULL DEFAULT now(),
    PRIMARY KEY (external_id, onboarding_period_id),
    FOREIGN KEY (onboarding_period_id, employee_id, employer_id)
        REFERENCES onboarding_period (id, employee_id, employer_id)
);
CREATE INDEX ON drug_preference (onboarding_period_id);

CREATE TABLE provider_preference (
    npi                  integer NOT NULL,
    name                 text,
    specialty            text,
    phone                text,
    provider_type        varchar(16),
    onboarding_period_id uuid NOT NULL,
    employee_id          uuid NOT NULL,
    employer_id          uuid NOT NULL,
    created_at           timestamptz(3) NOT NULL DEFAULT now(),
    updated_at           timestamptz(3) NOT NULL DEFAULT now(),
    PRIMARY KEY (npi, onboarding_period_id),
    FOREIGN KEY (onboarding_period_id, employee_id, employer_id)
        REFERENCES onboarding_period (id, employee_id, employer_id)
);
CREATE INDEX ON provider_preference (onboarding_period_id);

-- ---------------------------------------------------------------------------
-- The outcome: chosen plans, applications to carriers, and the activity trail
-- ---------------------------------------------------------------------------
CREATE TABLE benefit (
    id                                         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    benefit_type                               benefit_type NOT NULL,
    period_id                                  uuid NOT NULL,
    created_at                                 timestamptz(3) NOT NULL DEFAULT now(),
    updated_at                                 timestamptz(3) NOT NULL DEFAULT now(),
    employer_id                                uuid NOT NULL,
    employee_id                                uuid NOT NULL,
    member_id                                  text,
    status                                     benefit_status NOT NULL,
    submission_type                            submission_type,
    is_impersonated                            boolean,
    external_plan_id                           text,
    premium                                    numeric(12, 2) NOT NULL,
    self_pay_amount                            numeric(12, 2),
    is_hsa_eligible                            boolean,
    is_plan_manually_entered                   boolean NOT NULL DEFAULT false,
    plan_name                                  text,
    carrier_name                               text NOT NULL,
    deductible                                 numeric(12, 2),
    max_out_of_pocket                          numeric(12, 2),
    plan_benefits_summary_url                  text,
    employee_monthly_contribution              numeric(12, 2),
    employer_monthly_contribution              numeric(12, 2),
    self_report_type                           self_report_type NOT NULL DEFAULT 'NOT_APPLICABLE',
    is_combined_plan                           boolean NOT NULL DEFAULT false,
    extended_plan_details                      text,
    plan_market                                plan_market,
    plan_self_enroll_type                      self_enroll_type NOT NULL DEFAULT 'UNKNOWN',
    plan_policy_type                           policy_type,
    is_carrier_special_requests_confirmed      boolean NOT NULL DEFAULT false,
    is_state_exchange_special_requests_confirmed boolean NOT NULL DEFAULT false,
    is_aor_confirmed_by_employee               boolean,
    enrollment_agent_id                        uuid REFERENCES agent (id),
    submitted_at                               timestamptz(3),
    application_sent_at                        timestamptz(3),
    application_sent_by_first_name             text,
    application_sent_by_last_name              text,
    application_submission_method              application_submission_method,
    enrollment_confirmed_at                    timestamptz(3),
    confirmed_by_first_name                    text,
    confirmed_by_last_name                     text,
    initial_premium_payment_status             initial_premium_payment_status,
    auto_pay_status                            auto_pay_status,
    monthly_auto_pay_date                      smallint,
    is_monthly_auto_pay_date_end_of_month      boolean NOT NULL DEFAULT false,
    payment_method_override                    carrier_payment_method,
    FOREIGN KEY (period_id, employee_id, employer_id)
        REFERENCES onboarding_period (id, employee_id, employer_id),
    UNIQUE (id, employee_id, employer_id)
);
CREATE INDEX ON benefit (period_id);
CREATE INDEX ON benefit (employee_id);
CREATE INDEX ON benefit (employer_id);
CREATE INDEX ON benefit (enrollment_agent_id);

-- Which household members each plan covers.
CREATE TABLE benefit_to_insured (
    benefit_id uuid NOT NULL REFERENCES benefit (id) ON DELETE CASCADE,
    insured_id uuid NOT NULL REFERENCES insured (id) ON DELETE CASCADE,
    PRIMARY KEY (benefit_id, insured_id)
);
CREATE INDEX ON benefit_to_insured (insured_id);

CREATE TABLE carrier_application (
    id                         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    benefit_id                 uuid REFERENCES benefit (id) ON DELETE SET NULL,
    employer_id                uuid NOT NULL,
    employee_id                uuid NOT NULL,
    provider                   application_provider NOT NULL,
    application_id             text UNIQUE,
    policy_id                  text,
    issuer_member_id           text,
    is_synced_with_benefit     boolean NOT NULL DEFAULT false,
    status                     application_status NOT NULL,
    policy_status              policy_status,
    policy_status_updated_date text,
    payment_status             payment_status,
    payment_status_updated_date text,
    autopay_indicator          boolean,
    submitted_at               timestamptz(3),
    effectuated_at             timestamptz(3),
    terminated_at              timestamptz(3),
    created_at                 timestamptz(3) NOT NULL DEFAULT now(),
    updated_at                 timestamptz(3) NOT NULL DEFAULT now()
);
CREATE INDEX ON carrier_application (benefit_id);
CREATE INDEX ON carrier_application (employer_id);
CREATE INDEX ON carrier_application (employee_id);
CREATE INDEX ON carrier_application (status);

CREATE TABLE enrollment_activity_log (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    onboarding_period_id    uuid NOT NULL,
    employee_id             uuid NOT NULL,
    employer_id             uuid NOT NULL,
    benefit_ids             uuid[] DEFAULT '{}',
    benefit_types           benefit_type[] DEFAULT '{}',
    activity                enrollment_activity NOT NULL,
    performed_by_type       performer_type NOT NULL DEFAULT 'USER',
    performed_by_id         uuid,
    performed_by_email      text,
    performed_by_first_name text,
    performed_by_last_name  text,
    submission_type         submission_type,
    is_impersonated         boolean NOT NULL DEFAULT false,
    correlation_id          text,
    flow_id                 text,
    created_at              timestamptz(3) NOT NULL DEFAULT now(),
    updated_at              timestamptz(3) NOT NULL DEFAULT now(),
    metadata                jsonb,
    FOREIGN KEY (onboarding_period_id, employee_id, employer_id)
        REFERENCES onboarding_period (id, employee_id, employer_id)
);
CREATE INDEX ON enrollment_activity_log (onboarding_period_id);
CREATE INDEX ON enrollment_activity_log (employee_id);
CREATE INDEX ON enrollment_activity_log (employer_id);
CREATE INDEX ON enrollment_activity_log (correlation_id);

-- ---------------------------------------------------------------------------
-- Change capture: updates and deletes must carry the full old row
-- ---------------------------------------------------------------------------
DO $$
DECLARE t record;
BEGIN
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'app' LOOP
        EXECUTE format('ALTER TABLE app.%I REPLICA IDENTITY FULL', t.tablename);
    END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- What the application reads back from the lakehouse. Capture ignores this schema.
-- ---------------------------------------------------------------------------
CREATE TABLE serving.plan_recommendations (
    onboarding_period_id             uuid NOT NULL,
    rank                             smallint NOT NULL,
    plan_id                          text NOT NULL,
    plan_year                        integer NOT NULL,
    monthly_premium_after_allowance  numeric(12, 2) NOT NULL,
    expected_yearly_cost             numeric(12, 2) NOT NULL,
    bad_year_cost                    numeric(12, 2) NOT NULL,
    coverage_score                   double precision,
    total_score                      double precision NOT NULL,
    label                            text NOT NULL,
    calculated_at                    timestamptz NOT NULL,
    is_frozen                        boolean NOT NULL,
    PRIMARY KEY (onboarding_period_id, rank)
);
CREATE INDEX ON serving.plan_recommendations (plan_year);
