"""Lists the simulation draws from. Industry codes and drug codes are public; every name is invented."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Industry:
    naics: str
    title: str
    salary: int  # typical yearly pay of a full-time employee
    hourly: float  # share paid by the hour
    part_time: float
    turnover: float  # share of employees leaving per year
    names: tuple[str, ...]
    weight: float = 1.0
    named_after: str = "place"  # or "owner" (Bennett Law Group), or "family" (Bennett & Sons Plumbing)


INDUSTRIES = (
    Industry("722511", "Full-Service Restaurants", 35_000, 0.85, 0.35, 0.34, ("Kitchen", "Grill", "Dining Group"), 1.3, named_after="owner"),
    Industry("541511", "Custom Computer Programming Services", 101_000, 0.05, 0.03, 0.13, ("Software", "Digital", "Labs"), 1.4),
    Industry("541211", "Offices of Certified Public Accountants", 74_000, 0.10, 0.08, 0.10, ("Accounting", "CPA Group"), named_after="owner"),
    Industry("621111", "Offices of Physicians", 63_000, 0.50, 0.15, 0.13, ("Family Medicine", "Medical Associates"), 1.4),
    Industry("621210", "Offices of Dentists", 58_000, 0.60, 0.20, 0.14, ("Dental Group", "Family Dentistry"), 1.2, named_after="owner"),
    Industry("238220", "Plumbing, Heating, and Air-Conditioning Contractors", 57_000, 0.70, 0.04, 0.17, ("Plumbing", "Air & Heat"), 1.3, named_after="family"),
    Industry("238210", "Electrical Contractors and Other Wiring Installation Contractors", 59_000, 0.70, 0.03, 0.16, ("Electric",), named_after="family"),
    Industry("236220", "Commercial and Institutional Building Construction", 66_000, 0.55, 0.03, 0.17, ("Builders", "Construction"), 1.2, named_after="family"),
    Industry("484121", "General Freight Trucking, Long-Distance, Truckload", 56_000, 0.45, 0.03, 0.27, ("Freight", "Logistics"), named_after="family"),
    Industry("811111", "General Automotive Repair", 46_000, 0.75, 0.08, 0.18, ("Auto Care", "Garage"), named_after="family"),
    Industry("531210", "Offices of Real Estate Agents and Brokers", 58_000, 0.20, 0.12, 0.15, ("Realty", "Properties"), named_after="owner"),
    Industry("813110", "Religious Organizations", 43_000, 0.25, 0.25, 0.09, ("Community Church", "Fellowship")),
    Industry("813319", "Other Social Advocacy Organizations", 54_000, 0.15, 0.12, 0.12, ("Alliance", "Foundation")),
    Industry("611110", "Elementary and Secondary Schools", 49_000, 0.25, 0.15, 0.12, ("Academy", "School"), 1.1),
    Industry("624410", "Child Care Services", 33_500, 0.80, 0.28, 0.30, ("Early Learning", "Child Care")),
    Industry("623110", "Nursing Care Facilities (Skilled Nursing Facilities)", 41_000, 0.75, 0.22, 0.31, ("Senior Living", "Care Center"), 1.1),
    Industry("621610", "Home Health Care Services", 37_000, 0.80, 0.30, 0.32, ("Home Health", "Home Care"), 1.1),
    Industry("332710", "Machine Shops", 53_000, 0.75, 0.03, 0.14, ("Machine Works", "Precision"), named_after="family"),
    Industry("445110", "Supermarkets and Other Grocery Retailers", 34_500, 0.85, 0.38, 0.33, ("Market", "Foods")),
    Industry("541330", "Engineering Services", 91_000, 0.12, 0.04, 0.10, ("Engineering", "Design Partners")),
    Industry("541110", "Offices of Lawyers", 84_000, 0.12, 0.07, 0.10, ("Law Group", "Legal Partners"), named_after="owner"),
    Industry("561730", "Landscaping Services", 39_000, 0.85, 0.10, 0.28, ("Landscaping", "Lawn & Garden"), named_after="family"),
    Industry("561720", "Janitorial Services", 33_000, 0.88, 0.32, 0.33, ("Facility Services", "Cleaning")),
    Industry("523940", "Portfolio Management and Investment Advice", 97_000, 0.05, 0.04, 0.08, ("Wealth Partners", "Advisors"), named_after="owner"),
    Industry("423840", "Industrial Supplies Merchant Wholesalers", 57_000, 0.45, 0.04, 0.13, ("Supply", "Industrial"), named_after="family"),
    Industry("713940", "Fitness and Recreational Sports Centers", 36_000, 0.75, 0.42, 0.30, ("Fitness", "Athletic Club")),
    Industry("513210", "Software Publishers", 108_000, 0.03, 0.02, 0.12, ("Systems", "Data Services")),
    Industry("721110", "Hotels (except Casino Hotels) and Motels", 36_500, 0.80, 0.25, 0.32, ("Inn", "Hotels")),
)  # fmt: skip

COMPANY_WORDS = (
    "Desert Willow", "Copper Bluff", "Blue Heron", "Stonebridge", "Silver Oak", "Redbird", "Magnolia", "Lone Mesa",
    "Pine Hollow", "Quarry Lane", "Golden Prairie", "Maple Street", "Ironwood", "Peachtree Creek", "Morning Ridge", "Hilltop",
    "Clear Brook", "Falcon Ridge", "Old Mill", "Westbrook", "Larkspur", "Juniper Lane", "Three Rivers", "Bright Path",
    "Granite Peak", "Cottonwood", "Elm Crossing", "Harvest Lane", "Lakeview", "Whitetail", "Crescent", "Saguaro",
    "Buckhorn", "Cypress Bend", "Fern Hollow", "North Meadow", "Southfork", "Timberline", "Bluebonnet", "Millstone",
)  # fmt: skip

# Owners after whom a company is named.
OWNERS = (
    "Alvarez", "Barrett", "Bennett", "Calloway", "Carver", "Delgado", "Ellison", "Fletcher", "Garrison", "Hawthorne",
    "Ibarra", "Jennings", "Kessler", "Lawson", "Mercado", "Nolan", "Ortega", "Prescott", "Quintero", "Ramsey",
    "Sheridan", "Thornton", "Vaughn", "Whitaker",
)  # fmt: skip

# Common long-term medicines with their public RxNorm ingredient code.
DRUGS = (
    ("atorvastatin", "83367"), ("levothyroxine", "10582"), ("metformin", "6809"), ("lisinopril", "29046"),
    ("amlodipine", "17767"), ("metoprolol", "6918"), ("albuterol", "435"), ("omeprazole", "7646"), ("losartan", "52175"),
    ("gabapentin", "25480"), ("hydrochlorothiazide", "5487"), ("sertraline", "36437"), ("simvastatin", "36567"),
    ("montelukast", "88249"), ("escitalopram", "321988"), ("rosuvastatin", "301542"), ("bupropion", "42347"),
    ("furosemide", "4603"), ("pantoprazole", "40790"), ("trazodone", "10737"), ("fluticasone", "41126"),
    ("tamsulosin", "77492"), ("semaglutide", "1991302"), ("insulin glargine", "274783"),
)  # fmt: skip
SPECIALTIES = (
    "Family Medicine", "Internal Medicine", "Pediatrics", "Obstetrics & Gynecology", "Dermatology", "Cardiology",
    "Psychiatry", "Orthopedic Surgery", "Endocrinology", "Gastroenterology",
)  # fmt: skip
HR_SYSTEMS = ("PeopleNest", "RosterWorks", "PayPilot", "StaffLedger", None)
BROKERS = (
    "Keystone Benefits Advisors", "Lakeshore Insurance Partners", "Pinnacle Point Brokerage", "Heartland Benefit Group",
    "Compass Rose Insurance", "Sandstone Advisors", "Trailhead Benefits", "Bluewater Risk Partners", "Main Street Benefits",
    "Crossroads Insurance Services", "Oak & Anchor Brokerage", "Highline Benefits",
)  # fmt: skip
PARTNERS = ("Allied Benefits Network", "Open Prairie Payroll Partners", "Northgate HR Alliance")
# What the enrollment team does for the staff of an employer, and how often that is agreed.
RESPONSIBILITIES = (
    ("Full enrollment support", 0.55), ("Questions by phone and e-mail", 0.25), ("Only when HR asks for it", 0.12),
    ("Full enrollment support, also in Spanish", 0.08),
)  # fmt: skip
CLINICS = ("Family Clinic", "Medical Center", "Urgent Care", "Women's Health Center", "Physical Therapy")
# How often people say no for each reason, among those for whom the reason can be true.
WAIVE_REASONS = (
    ("Covered by a spouse's plan", 1.20), ("Has Medicaid", 0.22), ("Too expensive", 0.16), ("Covered by a parent's plan", 0.80),
    ("Has military or veteran coverage", 0.06), ("Other", 0.10),
)  # fmt: skip

# Dollars an hour, by state and year (US Department of Labor and the states). Georgia and Texas follow the federal law.
MINIMUM_WAGE = {
    "AZ": {2025: 14.70, 2026: 15.15, 2027: 15.65},
    "GA": {2025: 7.25, 2026: 7.25, 2027: 7.25},
    "OH": {2025: 10.70, 2026: 11.00, 2027: 11.40},
    "TX": {2025: 7.25, 2026: 7.25, 2027: 7.25},
}
# A year of 40 hours a week. Part-time jobs here have at least 20 hours a week.
HOURS_A_YEAR = {"FULL_TIME": 2_080, "PART_TIME": 1_040}

# What a part-time job pays, compared with the same job full-time: from and to.
PART_TIME_SHARE = (0.45, 0.68)
# How much more somebody earns after a promotion: from and to.
PROMOTION = (1.08, 1.18)
WAITING_DAYS = {"NONE": 0, "THIRTY_DAYS": 30, "SIXTY_DAYS": 60, "NINETY_DAYS": 90}


def lowest_pay(state: str, employment_type: str, year: int) -> int:
    """The least somebody may earn in a year, rounded up to a hundred dollars. Later years follow the last known one."""
    wage = MINIMUM_WAGE[state][min(year, max(MINIMUM_WAGE[state]))]
    return math.ceil(wage * HOURS_A_YEAR[employment_type] / 100) * 100
