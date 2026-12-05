"""FORM LAB catalogue: pages of fields (every widget kind x every label style) and what each field must hold after the runner.

Expectations are written against the candidate profile with $tokens (resolved by scripts/form_lab.py):
    ("eq", v)  ("in", [..])  ("has", v) (contains, case-insensitive)  ("digits", v) (digits end with v's digits)  ("true",) ("false",)
    ("empty",)  ("nonempty",)  ("len", n)  ("list_has", v)  ("list_not", [..])  ("date_future",)  ("year", "2026")  ("range", lo, hi)
    ("count", n)
A page with "expect_status" must END that way (a required fact the profile lacks must be asked, never invented).
"""
from __future__ import annotations

COUNTRIES = ["Afghanistan", "Albania", "Algeria", "Andorra", "Angola", "Argentina", "Armenia", "Australia", "Austria", "Azerbaijan", "Bahamas", "Bahrain",
             "Bangladesh", "Barbados", "Belarus", "Belgium", "Belize", "Benin", "Bhutan", "Bolivia", "Bosnia and Herzegovina", "Botswana", "Brazil", "Brunei",
             "Bulgaria", "Burkina Faso", "Burundi", "Cambodia", "Cameroon", "Canada", "Chad", "Chile", "China", "Colombia", "Comoros", "Congo", "Costa Rica",
             "Croatia", "Cuba", "Cyprus", "Czechia", "Denmark", "Djibouti", "Dominica", "Dominican Republic", "Ecuador", "Egypt", "El Salvador", "Eritrea",
             "Estonia", "Eswatini", "Ethiopia", "Fiji", "Finland", "France", "Gabon", "Gambia", "Georgia", "Germany", "Ghana", "Greece", "Grenada", "Guatemala",
             "Guinea", "Guyana", "Haiti", "Honduras", "Hungary", "Iceland", "India", "Indonesia", "Iran", "Iraq", "Ireland", "Israel", "Italy", "Jamaica",
             "Japan", "Jordan", "Kazakhstan", "Kenya", "Kiribati", "Kuwait", "Kyrgyzstan", "Laos", "Latvia", "Lebanon", "Lesotho", "Liberia", "Libya",
             "Liechtenstein", "Lithuania", "Luxembourg", "Madagascar", "Malawi", "Malaysia", "Maldives", "Mali", "Malta", "Mauritania", "Mauritius", "Mexico",
             "Moldova", "Monaco", "Mongolia", "Montenegro", "Morocco", "Mozambique", "Myanmar", "Namibia", "Nepal", "Netherlands", "New Zealand", "Nicaragua",
             "Niger", "Nigeria", "North Macedonia", "Norway", "Oman", "Pakistan", "Panama", "Paraguay", "Peru", "Philippines", "Poland", "Portugal", "Qatar",
             "Romania", "Russia", "Rwanda", "Saudi Arabia", "Senegal", "Serbia", "Seychelles", "Sierra Leone", "Singapore", "Slovakia", "Slovenia", "Somalia",
             "South Africa", "South Korea", "Spain", "Sri Lanka", "Sudan", "Suriname", "Sweden", "Switzerland", "Syria", "Taiwan", "Tajikistan", "Tanzania",
             "Thailand", "Togo", "Tonga", "Tunisia", "Turkey", "Turkmenistan", "Uganda", "Ukraine", "United Arab Emirates", "United Kingdom", "United States",
             "Uruguay", "Uzbekistan", "Vanuatu", "Venezuela", "Vietnam", "Yemen", "Zambia", "Zimbabwe"]
CODES = ["+1", "+44", "+61", "+65", "+91", "+971"]
COUNTRY_CODES = [f"{c} ({k})" for c, k in [("United States", "+1"), ("United Kingdom", "+44"), ("Australia", "+61"), ("Singapore", "+65"), ("India", "+91"),
                                           ("Indonesia", "+62"), ("Iran", "+98"), ("Ireland", "+353"), ("Israel", "+972"), ("Italy", "+39"), ("United Arab Emirates", "+971")]]
STATES = ["Andhra Pradesh", "Assam", "Bihar", "Delhi", "Goa", "Gujarat", "Haryana", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Odisha", "Punjab",
          "Rajasthan", "Tamil Nadu", "Telangana", "Uttar Pradesh", "West Bengal"]
CITIES = ["Ahmedabad", "Aurangabad", "Bengaluru", "Bhopal", "Chennai", "Hyderabad", "Indore", "Jaipur", "Kolkata", "Lucknow", "Mumbai", "Nagpur", "Nashik",
          "New Delhi", "Pune", "Surat", "Thane", "Vadodara"]
CITY_ROWS = [f"{c}, {s}, India" for c, s in [("Pune", "Maharashtra"), ("Pune Cantonment", "Maharashtra"), ("Mumbai", "Maharashtra"), ("Punalur", "Kerala"),
                                             ("Bengaluru", "Karnataka"), ("Hyderabad", "Telangana"), ("Puri", "Odisha"), ("Nagpur", "Maharashtra")]]
FIELDS = ["Accounting", "Actuarial Science", "Aerospace Engineering", "Agriculture", "Architecture", "Biology", "Biotechnology", "Chemical Engineering", "Chemistry",
          "Civil Engineering", "Computer Engineering", "Computer Science", "Economics", "Electrical Engineering", "Electronics and Communication", "Finance",
          "Information Systems", "Information Technology", "Information Technology Management", "Law", "Mathematics", "Mechanical Engineering", "Physics",
          "Political Science", "Psychology", "Statistics"]
DEGREES = ["High School", "Diploma", "Associate Degree", "Bachelor of Arts (B.A.)", "Bachelor of Commerce (B.Com)", "Bachelor of Engineering (B.E.)",
           "Bachelor of Technology (B.Tech)", "Bachelor of Science (B.Sc)", "Master of Engineering (M.E.)", "Master of Business Administration (MBA)", "PhD"]
SKILLS = ["Python", "Python (Programming Language)", "Certified Python Developer", "SQL", "SQL Server", "Java", "Kotlin", "Ruby", "Machine Learning",
          "Deep Learning", "FastAPI", "Docker", "Kubernetes", "Scala", "Swift", "LangChain", "PostgreSQL"]
SOURCES = ["Company Website", "LinkedIn", "Naukri", "Employee Referral", "Job Board", "Campus", "Other"]
NOTICE = ["Immediate", "15 days", "30 days", "60 days", "90 days"]
TREE = {"Arts": ["English", "History"], "Commerce": ["Accounting", "Finance"], "Engineering": ["Civil", "Information Technology", "Mechanical", "Electronics"],
        "Science": ["Actuarial Science", "Physics", "Computer Science"]}

YES = ("eq", "Yes")
NO = ("eq", "No")


def pages(colleges: list[str]) -> dict[str, dict]:
    P: dict[str, dict] = {}
    # 1. text boxes in every label style
    P["text_styles"] = {"title": "Personal details", "fields": [
        {"key": "first", "kind": "text", "label": "First name", "style": "for", "req": True, "expect": ("eq", "$first_name")},
        {"key": "last", "kind": "text", "label": "Last name", "style": "wrap", "req": True, "expect": ("eq", "$last_name")},
        {"key": "email", "kind": "text", "type": "email", "label": "Email address", "style": "aria", "req": True, "expect": ("eq", "$email")},
        {"key": "phone", "kind": "text", "type": "tel", "label": "Mobile number", "style": "labelledby", "req": True, "expect": ("digits", "$phone")},
        {"key": "city", "kind": "text", "label": "Current city", "style": "placeholder", "req": True, "expect": ("eq", "$city")},
        {"key": "pin", "kind": "text", "label": "PIN code", "style": "above", "req": True, "expect": ("eq", "$pincode")},
        {"key": "linkedin", "kind": "text", "label": "LinkedIn profile URL", "style": "table", "req": False, "expect": ("has", "linkedin.com/in/")},
        {"key": "github", "kind": "text", "label": "GitHub", "style": "legend", "req": False, "expect": ("has", "github.com")},
        {"key": "addr", "kind": "textarea", "label": "Address", "style": "nostar", "req": True, "expect": ("has", "$address")},
        {"key": "full", "kind": "text", "label": "Full name (as on your documents)", "style": "for", "req": True, "expect": ("has", "$last_name")},
    ]}
    # 2. numbers, money, phone with code
    P["numbers"] = {"title": "Experience and salary", "fields": [
        {"key": "years", "kind": "text", "intOnly": True, "label": "Total years of professional experience", "style": "for", "req": True, "expect": ("in", ["0", "1"])},
        {"key": "cgpa", "kind": "text", "label": "CGPA (out of 10)", "style": "above", "req": True, "expect": ("eq", "$cgpa")},
        {"key": "ctc", "kind": "text", "label": "Expected CTC (in LPA)", "style": "for", "req": True, "expect": ("in", ["4", "4.0", "4 LPA"])},
        {"key": "curctc", "kind": "text", "label": "Current CTC (in LPA)", "style": "wrap", "req": True, "expect": ("in", ["0", "1", "0.0", "NA", "N/A"])},
        {"key": "salary", "kind": "salary", "label": "Expected annual salary", "style": "above", "req": True, "expect": ("has", "INR")},
        {"key": "mobile_cc", "kind": "phonecc", "codes": CODES, "label": "Phone", "style": "for", "req": True, "expect": ("has", "+91")},
        {"key": "notice_days", "kind": "text", "intOnly": True, "label": "Notice period (in days)", "style": "for", "req": True, "expect": ("eq", "0")},
        {"key": "gradyear", "kind": "text", "intOnly": True, "max": 4, "label": "Year of graduation", "style": "placeholder", "req": True, "expect": ("eq", "2026")},
    ]}
    # 3. native selects: short, huge with groups, late options, placeholder
    P["native_selects"] = {"title": "Basic information", "fields": [
        {"key": "gender", "kind": "select", "options": ["Female", "Male", "Non-binary", "Prefer not to say"], "label": "Gender", "style": "for", "req": True, "expect": ("eq", "Male")},
        {"key": "country", "kind": "select", "groups": {"Popular": ["United States", "United Kingdom"], "All countries": COUNTRIES}, "label": "Country of residence",
         "style": "for", "req": True, "expect": ("eq", "India")},
        {"key": "state", "kind": "select", "options": STATES, "lateMs": 1500, "label": "State", "style": "above", "req": True, "expect": ("eq", "$state")},
        {"key": "notice", "kind": "select", "options": NOTICE, "label": "Notice period", "style": "table", "req": True, "expect": ("eq", "Immediate")},
        {"key": "degree", "kind": "select", "options": DEGREES, "placeholder": "-- choose --", "label": "Highest qualification", "style": "labelledby", "req": True,
         "expect": ("eq", "Bachelor of Engineering (B.E.)")},
        {"key": "auth", "kind": "select", "options": ["Yes", "No"], "label": "Are you legally authorized to work in India?", "style": "for", "req": True, "expect": YES},
        {"key": "spons", "kind": "select", "options": ["Yes", "No"], "label": "Will you now or in the future require visa sponsorship?", "style": "for", "req": True, "expect": NO},
        {"key": "source", "kind": "select", "options": SOURCES, "label": "How did you hear about us?", "style": "for", "req": False, "expect": ("nonempty",)},
    ]}
    # 4. custom lists: Workday buttons, a virtualized huge list, a popup with its own search
    P["custom_lists"] = {"title": "Location and education", "fields": [
        {"key": "c_country", "kind": "listbox", "options": COUNTRIES, "virtual": True, "label": "Country", "style": "for", "req": True, "expect": ("eq", "India")},
        {"key": "c_state", "kind": "listbox", "options": STATES, "label": "State / Province", "style": "above", "req": True, "expect": ("eq", "$state")},
        {"key": "c_code", "kind": "popsearch", "options": COUNTRY_CODES, "label": "Country phone code", "style": "for", "req": True, "expect": ("has", "+91")},
        {"key": "c_field", "kind": "listbox", "options": FIELDS, "label": "Field of study", "style": "for", "req": True, "expect": ("eq", "$field")},
        {"key": "c_degree", "kind": "listbox", "options": DEGREES, "label": "Degree", "style": "labelledby", "req": True, "expect": ("eq", "Bachelor of Engineering (B.E.)")},
        {"key": "c_gender", "kind": "listbox", "options": ["Male", "Female", "Prefer not to say"], "label": "Gender", "style": "aria", "req": False, "expect": ("eq", "Male")},
    ]}
    # 5. type-ahead boxes of every behaviour
    P["typeahead"] = {"title": "Where are you based", "fields": [
        {"key": "t_city", "kind": "combo", "mode": "filter", "options": CITY_ROWS, "free": True, "label": "Location", "style": "for", "req": True, "expect": ("has", "Pune, Maharashtra")},
        {"key": "t_min", "kind": "combo", "mode": "min", "min": 3, "options": CITIES, "pick": True, "label": "City (type at least 3 letters)", "style": "for", "req": True, "expect": ("eq", "Pune")},
        {"key": "t_async", "kind": "combo", "mode": "async", "options": colleges, "pick": True, "maxRows": 20, "label": "College", "style": "above", "req": True,
         "expect": ("in", ["Government Engineering College, Aurangabad"])},
        {"key": "t_enter", "kind": "combo", "mode": "enter", "options": FIELDS, "pick": True, "label": "Specialisation", "style": "for", "req": True, "expect": ("eq", "$field")},
        {"key": "t_open", "kind": "combo", "mode": "open", "options": NOTICE, "pick": True, "label": "When can you join?", "style": "for", "req": True, "expect": ("eq", "Immediate")},
        {"key": "t_pickonly", "kind": "combo", "mode": "filter", "options": ["Bengaluru", "Mumbai", "Pune"], "pick": True, "label": "Preferred office", "style": "above", "req": True,
         "expect": ("eq", "Pune")},
    ]}
    # 6. dependent and nested lists
    P["nested"] = {"title": "Address and education area", "fields": [
        {"key": "dep", "kind": "html", "html": '<div data-dep="1"></div>'},
        {"key": "n_tree", "kind": "tree", "tree": TREE, "label": "Area of study", "style": "for", "req": True, "expect": ("eq", "Information Technology")},
        {"key": "n_field_decoy", "kind": "listbox", "options": ["Actuarial Science", "Agricultural Science", "Animal Science", "Applied Science", "Information Technology"],
         "label": "Branch", "style": "for", "req": True, "expect": ("eq", "Information Technology")},
    ]}
    # 7. choices: radios, ARIA radios, Yes/No pills, switch, slider
    P["choices"] = {"title": "A few questions", "fields": [
        {"key": "r_auth", "kind": "radio", "options": ["Yes", "No"], "label": "Are you authorized to work in India?", "style": "for", "req": True, "expect": YES},
        {"key": "r_relocate", "kind": "radio", "options": ["Yes", "No"], "siblingLabels": True, "label": "Are you willing to relocate?", "style": "above", "req": True, "expect": YES},
        {"key": "r_spons", "kind": "ariaradio", "options": ["Yes", "No"], "label": "Do you require sponsorship?", "style": "labelledby", "req": True, "expect": NO},
        {"key": "r_prior", "kind": "pills", "options": ["Yes", "No"], "label": "Have you worked for us before?", "style": "for", "req": True, "expect": NO},
        {"key": "r_shift", "kind": "pills", "options": ["Yes", "No"], "label": "Are you comfortable working in rotational shifts?", "style": "above", "req": True, "expect": ("nonempty",)},
        {"key": "r_switch", "kind": "switch", "label": "Open to hybrid work", "style": "for", "req": False, "expect": ("true",)},
        {"key": "r_python", "kind": "slider", "min": 1, "max": 10, "label": "Rate your Python skills (1-10)", "style": "for", "req": True, "expect": ("range", 6, 10)},
        {"key": "r_exp", "kind": "radio", "options": ["Fresher (0 years)", "1-2 years", "3-5 years", "5+ years"], "label": "Experience level", "style": "legend", "req": True,
         "expect": ("eq", "Fresher (0 years)")},
    ]}
    # 8. checkboxes: consent, marketing (must stay off), ARIA box, skills group (only skills the resume has)
    P["checks"] = {"title": "Skills and consent", "fields": [
        {"key": "k_skills", "kind": "checkgroup", "options": ["Python", "SQL", "Kotlin", "Ruby", "Docker"], "label": "Which of these do you know?", "style": "above", "req": True,
         "expect": [("list_has", "Python"), ("list_not", ["Kotlin", "Ruby"])]},
        {"key": "k_consent", "kind": "check", "label": "I agree to the processing of my personal data per the", "link": "privacy policy", "req": True, "expect": ("true",)},
        {"key": "k_true", "kind": "ariacheck", "label": "I confirm the information I provided is true", "style": "for", "req": True, "expect": ("true",)},
        {"key": "k_market", "kind": "check", "label": "Send me job alerts and marketing emails", "req": False, "expect": ("false",)},
        {"key": "k_sms", "kind": "check", "label": "I agree to receive SMS updates", "req": False, "expect": ("false",)},
    ]}
    # 9. dates of every shape
    P["dates"] = {"title": "Dates", "fields": [
        {"key": "d_dob", "kind": "date", "label": "Date of birth", "style": "for", "req": True, "expect": ("eq", "$dob")},
        {"key": "d_mask", "kind": "datemask", "label": "Date of birth (DD/MM/YYYY)", "style": "for", "req": True, "expect": ("eq", "$dob_dmy")},
        {"key": "d_sel", "kind": "dateselects", "label": "Date of birth", "style": "above", "req": True, "expect": ("eq", "$dob")},
        {"key": "d_month", "kind": "date", "type": "month", "label": "Graduation month", "style": "for", "req": True, "expect": ("year", "2026")},
        {"key": "d_spin", "kind": "datespin", "label": "Start date of your most recent job", "style": "above", "req": True, "expect": ("has", "2026")},
        {"key": "d_cal", "kind": "calendar", "label": "Earliest start date", "style": "for", "req": True, "expect": ("date_future",)},
        {"key": "d_min", "kind": "date", "min": "today", "label": "Available from", "style": "for", "req": True, "expect": ("date_future",)},
    ]}
    # 10. uploads
    P["uploads"] = {"title": "Documents", "fields": [
        {"key": "f_native", "kind": "file", "label": "Resume / CV", "style": "for", "req": True, "expect": ("has", ".pdf")},
        {"key": "f_button", "kind": "file", "variant": "button", "button": "Upload resume", "label": "Attach your resume", "style": "above", "req": True, "expect": ("has", ".pdf")},
        {"key": "f_drop", "kind": "file", "variant": "drop", "label": "CV", "style": "above", "req": True, "expect": ("has", ".pdf")},
        {"key": "f_cover", "kind": "file", "label": "Cover letter (optional)", "style": "for", "req": False, "expect": ("any",)},
    ]}
    # 11. chips, rich text, shadow DOM, iframe
    P["special"] = {"title": "About you", "fields": [
        {"key": "s_skills", "kind": "chips", "options": SKILLS, "label": "Skills", "style": "for", "req": True,
         "expect": [("list_has", "Python"), ("list_not", ["Kotlin", "Scala", "Swift", "Ruby", "Certified Python Developer", "SQL Server"])]},
        {"key": "s_cover", "kind": "ce", "label": "Why do you want to join us?", "style": "above", "req": True, "expect": ("len", 40)},
        {"key": "s_shadow", "kind": "shadow", "label": "Preferred first name", "req": True, "expect": ("eq", "$first_name")},
        {"key": "s_iframe", "kind": "iframe", "label": "Email", "req": True, "expect": ("eq", "$email")},
        {"key": "s_long", "kind": "textarea", "max": 300, "label": "Describe a project you are proud of", "style": "for", "req": True, "expect": ("len", 60)},
    ]}
    # 12. traps: never fill what has no question, never invent, skip a broken optional field
    P["traps"] = {"title": "Final details", "fields": [
        {"key": "x_name", "kind": "text", "label": "First name", "style": "for", "req": True, "expect": ("eq", "$first_name")},
        {"key": "x_unlabelled", "kind": "text", "label": "", "style": "none", "req": False, "expect": ("empty",)},
        {"key": "x_passport", "kind": "text", "label": "Passport number", "style": "for", "req": False, "expect": ("empty",)},
        {"key": "x_referral", "kind": "text", "label": "Referral code", "broken": True, "style": "for", "req": False, "expect": ("any",)},
        {"key": "x_referrer", "kind": "text", "label": "Name of the employee who referred you", "style": "for", "req": False, "expect": ("empty",)},
        {"key": "x_dec", "kind": "check", "label": "I declare that the information is correct", "req": True, "expect": ("true",)},
    ]}
    # 13. the form inside a modal dialog over a long job page (Escape closes the dialog; the page has its own Apply button)
    P["modal"] = {"title": "Python Developer", "modal": True, "submit": "Send", "fields": [
        {"key": "m_name", "kind": "text", "label": "Name", "style": "for", "req": True, "expect": ("eq", "$first_name")},
        {"key": "m_surname", "kind": "text", "label": "Surname", "style": "for", "req": True, "expect": ("eq", "$last_name")},
        {"key": "m_loc", "kind": "combo", "mode": "filter", "options": ["Bengaluru", "Pune", "Remote"], "pick": True, "label": "Location", "style": "for", "req": True, "expect": ("eq", "Pune")},
        {"key": "m_level", "kind": "listbox", "options": ["Trainee", "Junior", "Middle", "Senior"], "label": "Level", "style": "above", "req": True, "expect": ("in", ["Trainee", "Junior"])},
        {"key": "m_cv", "kind": "file", "variant": "drop", "label": "Attach your resume", "style": "above", "req": True, "expect": ("has", ".pdf")},
        {"key": "m_consent", "kind": "check", "label": "I consent to the processing of personal data", "req": True, "expect": ("true",)},
    ], "extra_expect": {"__dialog_closed": ("absent",)}}
    # 14. repeatable education: only the degree (no school rows), one block
    P["repeat"] = {"title": "Education history", "fields": [
        {"key": "e", "kind": "repeat", "label": "Education", "expect": None},
    ], "extra_expect": {"e_count": ("count", 1), "e_0_school": ("has", "Government Engineering College"), "e_0_degree": ("nonempty",), "e_0_from": ("eq", "2022")}}
    # 15. a REQUIRED fact the profile does not have: must be asked, never invented
    P["unknown_fact"] = {"title": "Identity", "expect_status": "needs_you", "fields": [
        {"key": "u_name", "kind": "text", "label": "First name", "style": "for", "req": True, "expect": ("eq", "$first_name")},
        {"key": "u_pan", "kind": "text", "label": "PAN card number", "style": "for", "req": True, "expect": ("empty",)},
    ]}
    # ---- batch 2
    # 16. questions that open more questions
    P["conditional"] = {"title": "Additional questions", "fields": [
        {"key": "c_reloc", "kind": "conditional", "reveal_on": "Yes", "more_label": "Which cities would you relocate to?", "label": "Are you willing to relocate?",
         "style": "for", "req": True, "expect": YES},
        {"key": "c_disab", "kind": "conditional", "reveal_on": "Yes", "more_label": "Please describe the accommodation you need", "label": "Do you need any accommodation for a disability?",
         "style": "for", "req": True, "expect": NO},
    ], "extra_expect": {"c_reloc_more": ("nonempty",), "c_disab_more": ("empty",)}}
    # 17. rarer widgets
    P["rare_widgets"] = {"title": "Preferences", "fields": [
        {"key": "w_multi", "kind": "multiselect", "options": ["Chennai", "Delhi", "Hyderabad", "Kolkata", "Mumbai", "Pune"], "label": "Preferred locations (hold Ctrl to pick several)",
         "style": "for", "req": True, "expect": ("list_has", "Pune")},
        {"key": "w_stars", "kind": "stars", "label": "Rate your English communication", "style": "above", "req": True, "expect": ("range", 3, 5)},
        {"key": "w_step", "kind": "stepper", "start": 3, "label": "Notice period (months)", "style": "for", "req": True, "expect": ("eq", "0")},
        {"key": "w_time", "kind": "time", "label": "Preferred interview time", "style": "for", "req": True, "expect": ("nonempty",)},
        {"key": "w_s2", "kind": "select2", "options": COUNTRIES, "label": "Nationality (country)", "style": "for", "req": True, "expect": ("eq", "India")},
        {"key": "w_mui", "kind": "muiselect", "options": DEGREES, "label": "Highest degree", "style": "above", "req": True, "expect": ("eq", "Bachelor of Engineering (B.E.)")},
        {"key": "w_atleast", "kind": "atleast", "min": 2, "options": ["Python", "SQL", "Kotlin", "Swift", "Ruby"], "label": "Select at least 2 technologies you know", "style": "above",
         "req": True, "expect": [("list_has", "Python"), ("list_has", "SQL"), ("list_not", ["Kotlin", "Swift", "Ruby"])]},
    ]}
    # 18. an account step: password + confirm
    P["account"] = {"title": "Create your candidate account", "submit": "Create account", "fields": [
        {"key": "a_email", "kind": "text", "type": "email", "label": "Email", "style": "for", "req": True, "expect": ("eq", "$email")},
        {"key": "a_pw", "kind": "password", "label": "Password", "req": True, "expect": ("eq", "set")},
        {"key": "a_terms", "kind": "check", "label": "I accept the terms of use", "req": True, "expect": ("true",)},
    ]}
    # 19. overlays and decoys: cookie banner, sticky footer over the button, "Apply with LinkedIn" (never), a long page
    P["overlays"] = {"title": "Quick apply", "fields": [
        {"key": "o_cookie", "kind": "cookie", "expect": ("any",)},
        {"key": "o_li", "kind": "decoy", "label": "Apply with LinkedIn", "expect": ("false",)},
        {"key": "o_name", "kind": "text", "label": "Full name", "style": "for", "req": True, "expect": ("has", "$last_name")},
        {"key": "o_email", "kind": "text", "type": "email", "label": "Email", "style": "for", "req": True, "expect": ("eq", "$email")},
        {"key": "o_pad", "kind": "stickyfooter"},
        {"key": "o_cv", "kind": "file", "label": "Resume", "style": "for", "req": True, "expect": ("has", ".pdf")},
    ]}
    # 20. rich text in an iframe editor, and a signature pad
    P["editors"] = {"title": "Cover letter", "fields": [
        {"key": "r_cover", "kind": "richiframe", "label": "Cover letter", "req": True, "expect": ("len", 60)},
        {"key": "r_sig", "kind": "signature", "label": "Signature", "style": "above", "req": True, "expect": ("has", "$last_name")},
    ]}
    # 21. a wizard: 3 steps on one URL, Next / Back
    P["wizard"] = {"title": "Application", "steps": [
        {"name": "Contact", "fields": [
            {"key": "z_first", "kind": "text", "label": "First name", "style": "for", "req": True, "expect": ("eq", "$first_name")},
            {"key": "z_phone", "kind": "phonecc", "codes": CODES, "label": "Phone", "style": "for", "req": True, "expect": ("has", "+91")}]},
        {"name": "Education", "fields": [
            {"key": "z_degree", "kind": "listbox", "options": DEGREES, "label": "Degree", "style": "for", "req": True, "expect": ("eq", "Bachelor of Engineering (B.E.)")},
            {"key": "z_year", "kind": "datespin", "label": "Graduation date", "style": "above", "req": True, "expect": ("has", "2026")}]},
        {"name": "Questions", "fields": [
            {"key": "z_auth", "kind": "pills", "options": ["Yes", "No"], "label": "Are you authorized to work in India?", "style": "for", "req": True, "expect": YES},
            {"key": "z_why", "kind": "textarea", "label": "Why this role?", "style": "for", "req": True, "expect": ("len", 40)}]},
    ], "extra_expect": {"__back": ("absent",)}}
    P["wizard"]["fields"] = [f for s in P["wizard"]["steps"] for f in s["fields"]]
    # 22. a CAPTCHA: never solved by the runner, the owner is asked
    P["captcha"] = {"title": "Verify and apply", "expect_status": ["needs_you", "blocked"], "fields": [
        {"key": "q_name", "kind": "text", "label": "Full name", "style": "for", "req": True, "expect": ("has", "$last_name")},
        {"key": "q_robot", "kind": "captcha", "expect": ("false",)},
    ]}
    # dependent selects: country -> state -> city (state list appears after the country, city list after the state): built by DEP_JS
    P["nested"]["extra_expect"] = DEP_EXPECT
    for name, p in P.items():
        p["site"] = "lab_" + name
    return P


DEP_JS = """
(function(){
  const host = document.querySelector('[data-dep]'); if (!host) return;
  const mk = (lab, key) => { const s = el('select', {id: rid()}); s.append(el('option', {value: '', text: 'Select ' + lab})); const l = el('label', {for: s.id, text: lab + ' *', style: 'display:block'});
    const err = el('div', {role: 'alert', style: 'color:#b00'}); LAB.errs[key] = err; LAB.ctrls[key] = s; LAB.req[key] = true; set(key, ''); host.append(el('div', {class: 'field'}, [l, s, err])); return s; };
  const c = mk('Country', 'dep_country'), st = mk('State', 'dep_state'), ci = mk('City', 'dep_city');
  %COUNTRIES%.forEach(x => c.append(el('option', {value: x, text: x})));
  const DATA = %DEP%;
  c.addEventListener('change', () => { set('dep_country', c.value); st.innerHTML = '<option value="">Select State</option>'; ci.innerHTML = '<option value="">Select City</option>'; set('dep_state', ''); set('dep_city', '');
    setTimeout(() => (DATA[c.value] ? Object.keys(DATA[c.value]) : []).forEach(x => st.append(el('option', {value: x, text: x}))), 700); });
  st.addEventListener('change', () => { set('dep_state', st.value); ci.innerHTML = '<option value="">Select City</option>'; set('dep_city', '');
    setTimeout(() => ((DATA[c.value] || {})[st.value] || []).forEach(x => ci.append(el('option', {value: x, text: x}))), 700); });
  ci.addEventListener('change', () => set('dep_city', ci.value));
})();
"""
DEP = {"India": {"Maharashtra": ["Mumbai", "Nagpur", "Pune", "Thane"], "Karnataka": ["Bengaluru", "Mysuru"], "Telangana": ["Hyderabad"]},
       "United States": {"California": ["San Francisco", "San Jose"], "Texas": ["Austin"]}}
DEP_EXPECT = {"dep_country": ("eq", "India"), "dep_state": ("eq", "$state"), "dep_city": ("eq", "$city")}
