"""The standard certificates. Admins can edit the wording and design on the site.

A line written as  Label :: {field}  becomes a row of a table.
"""

TC_ROWS = [
    ("{student}", "Name of the student", "విద్యార్థి పేరు", "विद्यार्थी का नाम"),
    ("{admission_no}", "Admission number", "అడ్మిషన్ నంబర్", "प्रवेश संख्या"),
    ("{father}", "Father's name", "తండ్రి పేరు", "पिता का नाम"),
    ("{mother}", "Mother's name", "తల్లి పేరు", "माता का नाम"),
    ("{dob}", "Date of birth", "పుట్టిన తేదీ", "जन्म तिथि"),
    ("{admitted_on}", "Date of admission", "చేరిన తేదీ", "प्रवेश की तिथि"),
    ("{admitted_class}", "Class at admission", "చేరిన తరగతి", "प्रवेश के समय कक्षा"),
    ("{class}", "Last class studied", "చివరిగా చదివిన తరగతి", "अंतिम कक्षा"),
    ("{year}", "Academic year", "విద్యా సంవత్సరం", "शैक्षणिक वर्ष"),
    ("{last_attended}", "Last date of attendance", "చివరిగా హాజరైన తేదీ", "अंतिम उपस्थिति की तिथि"),
    ("{left_on}", "Date of leaving", "స్కూల్ విడిచిన తేదీ", "विद्यालय छोड़ने की तिथि"),
    ("{reason}", "Reason for leaving", "విడిచిన కారణం", "छोड़ने का कारण"),
    ("{conduct}", "Conduct", "ప్రవర్తన", "आचरण"),
    ("{dues}", "Fees and library dues", "ఫీజు, లైబ్రరీ బకాయిలు", "फ़ीस और पुस्तकालय बकाया"),
    ("{remarks}", "Remarks", "ఇతర వివరాలు", "टिप्पणी"),
]
tc = lambda n: "\n".join(f"{row[n]} :: {row[0]}" for row in TC_ROWS)
WIDE = dict(landscape=True, border="MUGGU", align="CENTER", title_size=32, text_size=15)

STANDARD = [
    dict(code="BON", name="Bonafide certificate", needs_approval=False, parents_ask=True, current_only=True, show_photo=True,
         title_en="Bonafide Certificate", title_te="బోనఫైడ్ సర్టిఫికెట్", title_hi="बोनाफाइड प्रमाण पत्र",
         en="This is to certify that {student}, child of {parent}, admission number {admission_no}, is a bonafide student of this school, studying in class {class} in the academic year {year}.\n\nDate of birth as per school records: {dob} ({dob_words}).\n\nThis certificate is given at the parent's request for the purpose of {purpose}.",
         te="{parent} గారి సంతానం {student}, అడ్మిషన్ నంబర్ {admission_no}, {year} విద్యా సంవత్సరంలో ఈ పాఠశాలలో {class} తరగతి చదువుతున్నారని ధృవీకరిస్తున్నాము.\n\nపాఠశాల రికార్డుల ప్రకారం పుట్టిన తేదీ: {dob}.\n\nతల్లిదండ్రుల కోరిక మేరకు ఈ సర్టిఫికెట్ ఇవ్వబడింది. ఉద్దేశ్యం: {purpose}.",
         hi="प्रमाणित किया जाता है कि {student}, अभिभावक {parent}, प्रवेश संख्या {admission_no}, शैक्षणिक वर्ष {year} में इस विद्यालय की कक्षा {class} में अध्ययनरत हैं।\n\nविद्यालय के अभिलेख के अनुसार जन्म तिथि: {dob}।\n\nयह प्रमाण पत्र अभिभावक के अनुरोध पर दिया गया है। उद्देश्य: {purpose}।"),
    dict(code="TC", name="Transfer certificate", parents_ask=True, parents_download=False, text_size=11, sign_left="Prepared by",
         title_en="Transfer Certificate", title_te="బదిలీ సర్టిఫికెట్", title_hi="स्थानांतरण प्रमाण पत्र", en=tc(1), te=tc(2), hi=tc(3)),
    dict(code="STU", name="Study certificate", parents_ask=True, title_en="Study Certificate", title_te="స్టడీ సర్టిఫికెట్", title_hi="अध्ययन प्रमाण पत्र",
         en="This is to certify that {student}, child of {parent}, admission number {admission_no}, studied in this school from {from_date} to {to_date}. The last class studied is {class}.\n\nConduct during this period: {conduct}.",
         te="{parent} గారి సంతానం {student}, అడ్మిషన్ నంబర్ {admission_no}, ఈ పాఠశాలలో {from_date} నుండి {to_date} వరకు చదివారని ధృవీకరిస్తున్నాము. చివరిగా చదివిన తరగతి: {class}.\n\nఈ కాలంలో ప్రవర్తన: {conduct}.",
         hi="प्रमाणित किया जाता है कि {student}, अभिभावक {parent}, प्रवेश संख्या {admission_no}, ने इस विद्यालय में {from_date} से {to_date} तक अध्ययन किया। अंतिम कक्षा: {class}।\n\nइस अवधि में आचरण: {conduct}।"),
    dict(code="CON", name="Conduct certificate", parents_ask=True, title_en="Conduct Certificate", title_te="ప్రవర్తన సర్టిఫికెట్", title_hi="आचरण प्रमाण पत्र",
         en="This is to certify that {student}, child of {parent}, admission number {admission_no}, of class {class}, is known to this school. To the best of our knowledge, the student's conduct is {conduct}.",
         te="{parent} గారి సంతానం {student}, అడ్మిషన్ నంబర్ {admission_no}, తరగతి {class}, ఈ పాఠశాల విద్యార్థి అని, మాకు తెలిసినంత వరకు ప్రవర్తన {conduct} అని ధృవీకరిస్తున్నాము.",
         hi="प्रमाणित किया जाता है कि {student}, अभिभावक {parent}, प्रवेश संख्या {admission_no}, कक्षा {class}, इस विद्यालय के विद्यार्थी हैं। हमारी जानकारी के अनुसार इनका आचरण {conduct} है।"),
    dict(code="CRS", name="Course completion certificate", title_en="Course Completion Certificate", title_te="కోర్సు పూర్తి సర్టిఫికెట్", title_hi="पाठ्यक्रम पूर्णता प्रमाण पत्र",
         en="This is to certify that\n\n{student}\n\nhas successfully completed the course {course}, held from {from_date} to {to_date}.",
         te="{student}\n\n{from_date} నుండి {to_date} వరకు జరిగిన {course} కోర్సును విజయవంతంగా పూర్తి చేశారని ధృవీకరిస్తున్నాము.",
         hi="प्रमाणित किया जाता है कि\n\n{student}\n\nने {from_date} से {to_date} तक आयोजित पाठ्यक्रम {course} सफलतापूर्वक पूरा किया है।", **WIDE),
    dict(code="ACH", name="Achievement certificate", needs_approval=False, title_en="Certificate of Achievement", title_te="ప్రతిభా పురస్కారం", title_hi="उपलब्धि प्रमाण पत्र",
         en="This certificate is proudly given to\n\n{student}\n\nof class {class} for {position} in {event}, held on {event_date}.",
         te="{event_date} న జరిగిన {event} లో {position} సాధించిన {class} తరగతి విద్యార్థి\n\n{student}\n\nకు ఈ సర్టిఫికెట్ అందజేస్తున్నాము.",
         hi="{event_date} को आयोजित {event} में {position} के लिए कक्षा {class} के विद्यार्थी\n\n{student}\n\nको यह प्रमाण पत्र प्रदान किया जाता है।", **WIDE),
]
