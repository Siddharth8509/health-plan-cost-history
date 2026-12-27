"""What the plan vendor sends: nine CSV files per state and plan year.

Every column arrives as text and is stored as text in bronze. The silver jobs give the values their meaning.
A file with a column that is not listed here stops the load, because its meaning has to be checked first.
"""

from __future__ import annotations

PIPELINE = "plan_feed"  # what all steps are called in the run log

AGES = tuple(range(66))  # one price column per age, 0 to 65
AGE_COLUMNS = tuple(f"age_{age}" for age in AGES)

# fmt: off
FILES: dict[str, tuple[str, ...]] = {
    "plans": (
        "carrier_name", "display_name", "effective_date", "expiration_date", "name", "plan_type",
        "service_area_id", "source", "type", "adult_dental", "age29_rider", "ambulance",
        "benefits_summary_url", "buy_link", "child_dental", "child_eyewear", "child_eye_exam",
        "customer_service_phone_number", "durable_medical_equipment", "diagnostic_test", "dp_rider",
        "drug_formulary_url", "emergency_room", "family_drug_deductible", "family_drug_moop",
        "family_medical_deductible", "family_medical_moop", "fp_rider", "generic_drugs",
        "habilitation_services", "hios_issuer_id", "home_health_care", "hospice_service",
        "hsa_eligible", "id", "imaging", "individual_drug_deductible", "individual_drug_moop",
        "individual_medical_deductible", "individual_medical_moop", "inpatient_birth",
        "inpatient_facility", "inpatient_mental_health", "inpatient_physician", "inpatient_substance",
        "level", "logo_url", "non_preferred_brand_drugs", "on_market", "off_market",
        "out_of_network_coverage", "outpatient_facility", "outpatient_mental_health",
        "outpatient_physician", "outpatient_substance", "plan_market", "preferred_brand_drugs",
        "prenatal_postnatal_care", "preventative_care", "primary_care_physician",
        "rehabilitation_services", "skilled_nursing", "specialist", "specialty_drugs", "urgent_care",
        "actuarial_value", "chiropractic_services", "coinsurance", "embedded_deductible", "gated",
        "imaging_center", "imaging_physician", "lab_test", "mail_order_rx",
        "nonpreferred_generic_drug_share", "nonpreferred_specialty_drug_share",
        "outpatient_ambulatory_care_center", "plan_calendar", "prenatal_care", "postnatal_care",
        "skilled_nursing_facility_365", "essential_health_benefits_percentage", "covered_ages",
        "formulary_name", "issuer_plan_code", "key_benefits_complete", "sbc_name", "updated_at",
        "actively_marketed", "network_size", "premium", "premium_subsidized", "package_codes",
        "network_name", "plan_coinsurance", "inpatient_birth_physician", "infertility_treatment_rider",
        "abortion_rider", "telemedicine", "plan_ancestors", "carrier_disclaimers",
        "estimated_actuarial_value", "summary_of_benefits_url", "network_provider_directory_url",
        "cms_quality_ratings_overall", "cms_quality_ratings_medical_care",
        "cms_quality_ratings_member_experience", "cms_quality_ratings_plan_administration",
        "carrier_brand_id", "standardized_plan",
    ),
    "pricings": (
        *(c for age in AGES for c in (f"age_{age}", f"age_{age}_tobacco")),
        "child_only", "family", "fixed_price", "plan_id", "rating_area_id", "single",
        "single_and_children", "single_and_spouse", "effective_date", "single_tobacco",
        "expiration_date", "source", "updated_at",
    ),
    "issuers": (
        "id", "name", "alternate_name", "logo_path",
    ),
    "counties": (
        "id", "name", "state_id", "rating_area_count", "service_area_count",
    ),
    "rating_areas": (
        "id", "state_id",
    ),
    "service_areas": (
        "id", "issuer_id", "name",
    ),
    "plan_counties": (
        "plan_id", "county_id",
    ),
    "zip_counties": (
        "id", "rating_area_id", "county_id", "zip_code_id",
    ),
    "service_area_zip_counties": (
        "county_id", "service_area_id", "zip_code_id",
    ),
}
# fmt: on

# What identifies one line of each file, within its state and plan year.
KEYS: dict[str, tuple[str, ...]] = {
    "plans": ("id",),
    "pricings": ("plan_id", "rating_area_id"),
    "issuers": ("id",),
    "counties": ("id",),
    "rating_areas": ("id",),
    "service_areas": ("id",),
    "plan_counties": ("plan_id", "county_id"),
    "zip_counties": ("county_id", "zip_code_id"),
    "service_area_zip_counties": ("service_area_id", "county_id", "zip_code_id"),
}

# The 40 columns of the plans file that describe a benefit as free text, for example
# "In-Network: $40 / Out-of-Network: Not Covered".
BENEFIT_COLUMNS: tuple[str, ...] = (
    "ambulance",
    "child_dental",
    "child_eyewear",
    "child_eye_exam",
    "durable_medical_equipment",
    "diagnostic_test",
    "emergency_room",
    "generic_drugs",
    "habilitation_services",
    "home_health_care",
    "hospice_service",
    "imaging",
    "inpatient_birth",
    "inpatient_facility",
    "inpatient_mental_health",
    "inpatient_physician",
    "inpatient_substance",
    "non_preferred_brand_drugs",
    "outpatient_facility",
    "outpatient_mental_health",
    "outpatient_physician",
    "outpatient_substance",
    "preferred_brand_drugs",
    "prenatal_postnatal_care",
    "preventative_care",
    "primary_care_physician",
    "rehabilitation_services",
    "skilled_nursing",
    "specialist",
    "specialty_drugs",
    "urgent_care",
    "imaging_center",
    "imaging_physician",
    "lab_test",
    "nonpreferred_generic_drug_share",
    "nonpreferred_specialty_drug_share",
    "outpatient_ambulatory_care_center",
    "prenatal_care",
    "postnatal_care",
    "inpatient_birth_physician",
)

# How the vendor writes the level of a plan, and what we call it.
METAL_LEVELS = {
    "bronze": "Bronze", "expanded_bronze": "Expanded Bronze", "silver": "Silver", "gold": "Gold",
    "platinum": "Platinum", "catastrophic": "Catastrophic",
}  # fmt: skip
# Our name for each yearly limit that a plan must have, and the vendor's column with its text.
MEDICAL_LIMITS = {
    "medical_deductible_individual": "individual_medical_deductible",
    "medical_deductible_family": "family_medical_deductible",
    "medical_maximum_out_of_pocket_individual": "individual_medical_moop",
    "medical_maximum_out_of_pocket_family": "family_medical_moop",
}
# Everything else stays text, but silver converts these columns. Spark stops at a value that it can't convert, so the check
# of a delivery looks at all of them first (delivery.py says which values can be read).
FLAGS = (
    "hsa_eligible", "on_market", "off_market", "gated", "adult_dental", "out_of_network_coverage", "telemedicine",
    "standardized_plan", "actively_marketed",
)  # fmt: skip
RATINGS = tuple(
    f"cms_quality_ratings_{part}"
    for part in ("overall", "medical_care", "member_experience", "plan_administration")
)
CONVERTED: dict[str, dict[str, tuple[str, ...]]] = {
    "plans": {
        "yes or no": FLAGS,
        "a whole number": ("network_size", *RATINGS),
        "a number": ("coinsurance", "actuarial_value"),
        "a date": ("effective_date", "expiration_date"),
        "a moment": ("updated_at",),
    },
    "pricings": {"an amount": tuple(c for age in AGE_COLUMNS for c in (age, f"{age}_tobacco"))},
}
# Plans only for children have the child's price at every age. They are left out.
CHILD_ONLY = "allows child-only"
