from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from .data import Product

LANGUAGE_NAMES = {
    "en": ("english", "अंग्रेजी", "अंग्रेज़ी", "इंग्लिश"), "hi": ("hindi", "हिंदी", "हिन्दी"),
    "gu": ("gujarati", "ગુજરાતી"), "mr": ("marathi", "मराठी"), "ta": ("tamil", "தமிழ்"),
    "te": ("telugu", "తెలుగు"), "kn": ("kannada", "ಕನ್ನಡ"), "ml": ("malayalam", "മലയാളം"),
    "bn": ("bengali", "bangla", "বাংলা"), "or": ("odia", "ଓଡ଼ିଆ"), "as": ("assamese", "অসমীয়া"),
}

YES = (
    "yes", "yes please", "yeah", "yep", "correct", "that's right", "this is", "speaking",
    "haan", "han", "ha", "ji", "haan ji", "ji haan", "boliye", "हाँ", "हां", "हा", "जी", "जी हाँ",
    "जी हां", "बोलिए", "बोलीए", "हाँ बोलिए", "हां बोलिए", "हा बोलीए", "येस", "હા", "हो", "होय", "ஆம்", "ஆமாம்", "అవును", "ಹೌದು", "അതെ",
    "হ্যাঁ", "ହଁ", "হয়",
)
NO = ("no", "nahi", "nahin", "नहीं", "ના", "नाही", "இல்லை", "లేదు", "ಇಲ್ಲ", "ഇല്ല", "না", "ନା", "নহয়")
CONFIRM = (
    "confirm", "place it", "place the order", "go ahead", "that's correct", "yes that's right",
    "yes that's correct", "i confirm", "i confirm the order", "yes confirm", "yes confirm the order",
    "yes place the order", "yes place it", "yes go ahead", "yes please place the order",
    "yes please confirm", "confirm the order", "book it", "yes book it", "that is correct",
    "kar dijiye", "confirm kar dijiye", "haan confirm kar dijiye", "haan kar dijiye",
    "हाँ ऑर्डर कर दीजिए", "ऑर्डर कर दीजिए", "ऑर्डर पक्का कर दीजिए", "हाँ पक्का कर दीजिए", "पक्का कर दीजिए", "हाँ कन्फर्म कर दीजिए",
    "कन्फर्म कर दीजिए", "हाँ कंफर्म कर दीजिए", "कंफर्म कर दीजिए", "हाँ कर दीजिए",
    "હા ઓર્ડર કરો", "ऑर्डर करा", "ஆர்டரை பதிவு செய்யுங்கள்", "ఆర్డర్ చేయండి", "ಆರ್ಡರ್ ಮಾಡಿ",
    "ഓർഡർ നൽകൂ", "অর্ডার করুন", "ଅର୍ଡର କରନ୍ତୁ", "অৰ্ডাৰ কৰক",
)

PHRASES = {
    "optout": ("do not call", "don't call again", "don't call me", "never call", "stop calling", "remove my number",
               "phone mat", "call mat", "फोन मत", "कॉल मत", "ફોન ન કરશો", "फोन करू नका", "அழைக்காதீர்கள்",
               "కాల్ చేయవద్దు", "ಕರೆ ಮಾಡಬೇಡಿ", "വിളിക്കരുത്", "ফোন করবেন না", "ଫୋନ୍ କରନ୍ତୁ ନାହିଁ", "ফোন নকৰিব"),
    "wrong": ("wrong number", "wrong retailer", "wrong shop", "different shop", "not the retailer", "not that shop",
              "not friends provisions", "this is not", "galat number", "galat dukaan", "गलत नंबर", "यह दुकान नहीं",
              "தவறான எண்", "ভুল নম্বর", "ખોટો નંબર", "चुकीचा नंबर"),
    "callback": ("call back", "call me", "callback", "call later", "call after", "ring back", "ring me", "busy",
                 "baad mein call", "baad mein phone", "vyast", "बाद में फोन", "बाद में कॉल", "व्यस्त",
                 "પછી ફોન", "नंतर फोन", "பிறகு அழை", "తర్వాత ఫోన్", "ನಂತರ ಕರೆ", "പിന്നെ വിളി",
                 "পরে ফোন", "ପରେ ଫୋନ୍", "পিছত ফোন"),
    "human": ("human", "representative", "sales rep", "real person", "manager", "talk to someone", "agent please",
              "aadmi", "representative se", "प्रतिनिधि", "इंसान", "प्रतिनिधि से बात", "प्रतिनिधी", "பிரதிநிதி",
              "ప్రతినిధి", "ಪ್ರತಿನಿಧಿ", "പ്രതിനിധി", "প্রতিনিধি", "ପ୍ରତିନିଧି", "প্ৰতিনিধি", "પ્રતિનિધિ"),
    "complaint": ("complaint", "wrong quantity", "wrong product", "wrong order", "incorrect order", "short delivery", "wrong number of",
                  "incorrect quantity", "missing items", "arrived damaged", "last order was wrong", "delivery issue",
                  "galat aaya", "galat quantity", "galat maal", "गलत मात्रा", "गलत सामान", "शिकायत", "ફરિયાદ",
                  "तक्रार", "புகார்", "ఫిర్యాదు", "ದೂರು", "പരാതി", "অভিযোগ", "ଅଭିଯୋଗ"),
    "discount": ("discount", "lower the price", "cheaper rate", "special rate", "chhoot", "छूट", "डिस्काउंट",
                 "ડિસ્કાઉન્ટ", "सवलत", "தள்ளுபடி", "తగ్గింపు", "ರಿಯಾಯಿತಿ", "വിലക്കിഴിവ്", "ছাড়", "ରିହାତି"),
    "insight": ("competitor", "rival brand", "competing brand", "market promotion", "प्रतियोगी", "competitor ka",
                "प्रतिस्पर्धी", "போட்டியாளர்", "প্রতিযোগী"),
    "decline": ("not interested", "no order", "nothing today", "don't need", "do not need", "stocked up", "no thanks",
                "that's all bye", "nahi chahiye", "aaj nahi", "स्टॉक पूरा", "नहीं चाहिए", "आज नहीं", "જોઈતું નથી",
                "नको", "வேண்டாம்", "వద్దు", "ಬೇಡ", "വേണ്ട", "লাগবে না", "ଦରକାର ନାହିଁ", "নালাগে"),
    "finish": ("that's all", "that is all", "nothing else", "no more", "read back", "summarize", "summary", "review order",
               "done", "bas", "bas itna", "बस", "बस इतना", "ऑर्डर बताइए", "এটুকুই", "இதுவே போதும்", "બસ"),
    "price": ("price", "how much is", "cost", "rate", "mrp", "billing", "daam", "kimat", "keemat", "भाव",
              "दाम", "कीमत", "एमआरपी", "કિંમત", "किंमत", "விலை", "ధర", "ಬೆಲೆ", "വില", "দাম", "ଦାମ"),
    "packs": ("pack size", "sizes do you", "sizes are", "which pack", "what sizes", "pack sizes", "kaun se pack",
              "कौन से पैक", "पैक साइज", "எந்த அளவு", "কোন প্যাক"),
    "stock": ("in stock", "available", "do you have", "have you got", "how many do you have", "how many are left", "stock check", "उपलब्ध", "मिलेगा",
              "ઉપલબ્ધ", "கிடைக்குமா", "అందుబాటులో", "ಲಭ್ಯ", "স্টক আছে"),
    "recommend": ("recommend", "suggest", "usual order", "what should i", "show products", "what is due",
                  "kya suggest", "क्या सुझा", "सुझाव", "என்ன பரிந்துரை", "શું સૂચવ"),
    "unclear_qty": ("a few", "some more", "little more", "a bit more", "thoda aur", "कुछ और", "थोड़ा और", "थोड़े ज्यादा"),
    "replace": ("make", "change", "replace", "instead", "actually", "only", "correct", "set it", "kar do", "कर दो",
                "कर दीजिए", "की जगह", "बदल", "सिर्फ", "બદલો", "மாற்று", "বদল"),
    "increment": ("more", "extra", "additional", "aur badha", "और बढ़ा", "अतिरिक्त", "और जोड़", "আরও", "மேலும்"),
    "remove": ("remove", "cancel the", "take off", "drop the", "get rid of", "hata", "हटा", "निकाल"),
    "add": ("send", "give", "order", "want", "need", "add", "bhej", "de do", "de dijiye", "chahiye", "भेज",
            "दे दो", "दे दीजिए", "चाहिए", "જોઈએ", "મોકલો", "पाठवा", "வேண்டும்", "அனுப்ப", "కావాలి", "పంప",
            "ಕಳುಹಿಸಿ", "ಬೇಕು", "വേണം", "അയക്കൂ", "পাঠান", "দিন", "ପଠାନ୍ତୁ", "পঠিয়াওক"),
}

# Canonical names include common Hindi spellings and transliterations from Indic ASR.
ALIASES = {
    "parachute": ("parachutes", "parachut", "para shoot", "पैराशूट", "पैराशुट", "पेराशूट", "पराशूट", "पैराशूट का", "पेरा शूट", "पैरा शूट", "पेरा शुट",
                  "પેરાશૂટ", "पॅराशूट", "பாராசூட்", "పారాచూట్", "ಪ್ಯಾರಾಚೂಟ್", "പാരച്യൂട്ട്",
                  "প্যারাসুট", "প্যারাশুট", "ପାରାସୁଟ", "পেৰাচুট"),
    "saffola": ("safola", "safflower", "sepholar", "safolla", "cifolo", "cifola", "cephalo", "सफोला", "सैफोला", "सफ़ोला", "સફોલા", "சஃபோலா",
                "சஃபோலா", "సఫోలా", "ಸಫೋಲಾ", "സഫോള", "সাফোলা", "ସଫୋଲା", "চাফোলা"),
    "livon": ("live on", "liveon", "लिवॉन", "लिवोन", "લિવોન", "லிவான்", "లివాన్", "ಲಿವಾನ್", "লিভন"),
    "set wet": ("setwet", "सेट वेट", "સેટ વેટ", "செட் வெட்", "সেট ওয়েট"),
    "nihar": ("neehaar", "निहार", "નીહાર", "நிஹார்", "নিহার"),
    "gold": ("गोल्ड", "ગોલ્ડ", "கோல்ட்", "గోల్డ్", "গোল্ড"),
    "active": ("एक्टिव", "ऐक्टिव", "એક્ટિવ", "ஆக்டிவ்", "অ্যাক্টিভ"),
    "oats": ("ओट्स", "ઓટ્સ", "ஓட்ஸ்", "ఓట్స్", "ওটস"),
    "masala": ("मसाला", "મસાલા", "மசாலா", "మసాలా", "মসলা"),
    "jasmine": ("जैस्मिन", "जैस्मीन", "जैसमिन", "જેસ્મિન", "ஜாஸ்மின்"),
    "aloe vera": ("aloe", "एलोवेरा", "एलो वेरा", "એલોવેરા", "அலோ வேரா"),
    "hair cream": ("हेयर क्रीम", "ஹேர் கிரீம்"),
    "hair gel": ("हेयर जेल", "ஹேர் ஜெல்"),
    "deodorant": ("deo", "डियो", "डिओ", "डिओडरेंट", "டியோ"),
    "serum": ("सीरम", "सिरम", "சீரம்", "সিরাম"),
    "coconut oil": ("nariyal tel", "nariyal oil", "नारियल तेल", "कोकोनट ऑयल", "தேங்காய் எண்ணெய்",
                    "નાળિયેર તેલ", "নারকেল তেল"),
    "honey": ("शहद", "हनी", "தேன்"),
    "peanut butter": ("पीनट बटर", "पीनट बट्टार", "பீனட் பட்டர்"),
    "ml": ("m l", "milliliter", "milliliters", "millilitre", "millilitres", "एमएल", "एम एल", "आम एल", "मिलीलीटर",
           "मिलिलिटर", "मिली लिटर", "मिली लीटर", "मेली लिटर", "மில்லி", "મિલી", "మిల్లీ", "মিলি"),
    "litre": ("liter", "litre", "liters", "litres", "ltr", "ltrs", "l", "लीटर", "लिटर",
              "લિટર", "லிட்டர்", "లీటర్", "ಲೀಟರ್", "ലിറ്റർ", "লিটার", "ଲିଟର"),
    "g": ("gram", "grams", "gm", "gms", "ग्राम", "ग्राम्स", "ગ્રામ", "கிராம்", "গ্রাম"),
    "kg": ("kilograms", "kilogram", "kilo", "kilos", "केजी", "किलो", "किलोग्राम", "કિલો", "கிலோ", "কেজি"),
    "pieces": ("piece", "pcs", "pc", "units", "unit", "packs", "pack", "bottles", "bottle", "sachet", "sachets",
               "पीस", "पीसेस", "पैक", "पैकेट", "बोतल", "બોટલ", "பாட்டில்", "బాటిల్", "পিস"),
    "box": ("boxes", "cartons", "carton", "case", "cases", "dabba", "dabbe", "डिब्बे", "डिब्बा", "बॉक्स", "பெட்டி"),
    "dozen": ("darjan", "darzan", "दर्जन", "ડઝન", "டஜன்", "ডজন"),
}

DIGIT_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "saat": 7,
    "aath": 8, "nau": 9, "das": 10, "dus": 10, "gyarah": 11, "barah": 12, "terah": 13, "chaudah": 14,
    "pandrah": 15, "solah": 16, "satrah": 17, "atharah": 18, "unnis": 19, "bees": 20, "bis": 20,
    "pachees": 25, "pachis": 25, "tees": 30, "chalis": 40, "pachas": 50,
}
for words in (
    "शून्य एक दो तीन चार पांच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस",
    "શૂન્ય એક બે ત્રણ ચાર પાંચ છ સાત આઠ નવ દસ અગિયાર બાર તેર ચૌદ પંદર સોળ સત્તર અઢાર ઓગણીસ વીસ",
    "शून्य एक दोन तीन चार पाच सहा सात आठ नऊ दहा अकरा बारा तेरा चौदा पंधरा सोळा सतरा अठरा एकोणीस वीस",
    "பூஜ்யம் ஒன்று இரண்டு மூன்று நான்கு ஐந்து ஆறு ஏழு எட்டு ஒன்பது பத்து பதினொன்று பன்னிரண்டு பதின்மூன்று பதினான்கு பதினைந்து பதினாறு பதினேழு பதினெட்டு பத்தொன்பது இருபது",
    "సున్నా ఒకటి రెండు మూడు నాలుగు ఐదు ఆరు ఏడు ఎనిమిది తొమ్మిది పది పదకొండు పన్నెండు పదమూడు పద్నాలుగు పదిహేను పదహారు పదిహేడు పద్దెనిమిది పంతొమ్మిది ఇరవై",
    "ಸೊನ್ನೆ ಒಂದು ಎರಡು ಮೂರು ನಾಲ್ಕು ಐದು ಆರು ಏಳು ಎಂಟು ಒಂಬತ್ತು ಹತ್ತು ಹನ್ನೊಂದು ಹನ್ನೆರಡು ಹದಿಮೂರು ಹದಿನಾಲ್ಕು ಹದಿನೈದು ಹದಿನಾರು ಹದಿನೇಳು ಹದಿನೆಂಟು ಹತ್ತೊಂಬತ್ತು ಇಪ್ಪತ್ತು",
    "പൂജ്യം ഒന്ന് രണ്ട് മൂന്ന് നാല് അഞ്ച് ആറ് ഏഴ് എട്ട് ഒൻപത് പത്ത് പതിനൊന്ന് പന്ത്രണ്ട് പതിമൂന്ന് പതിനാല് പതിനഞ്ച് പതിനാറ് പതിനേഴ് പതിനെട്ട് പത്തൊൻപത് ഇരുപത്",
    "শূন্য এক দুই তিন চার পাঁচ ছয় সাত আট নয় দশ এগারো বারো তেরো চৌদ্দ পনেরো ষোলো সতেরো আঠারো উনিশ বিশ",
    "ଶୂନ୍ୟ ଏକ ଦୁଇ ତିନି ଚାରି ପାଞ୍ଚ ଛଅ ସାତ ଆଠ ନଅ ଦଶ ଏଗାର ବାର ତେର ଚଉଦ ପନ୍ଦର ଷୋହଳ ସତର ଅଠର ଊଣେଇଶ କୋଡ଼ିଏ",
    "শূন্য এক দুই তিনি চাৰি পাঁচ ছয় সাত আঠ ন দশ এঘাৰ বাৰ তেৰ চৈধ্য পোন্ধৰ ষোল্ল সোতৰ ওঠৰ ঊনৈছ বিশ",
):
    DIGIT_WORDS.update({word: i for i, word in enumerate(words.split())})
DIGIT_WORDS.update({"पाँच": 5, "छः": 6, "पन्द्रह": 15, "पच्चीस": 25, "तीस": 30, "चालीस": 40, "पचास": 50})

PRODUCT_TERMS = {
    "coconut oil": {"P001", "P002", "P003", "P017", "P018"}, "jasmine": {"P004"}, "aloe vera": {"P005"},
    "gold": {"P006", "P007"}, "active": {"P008"}, "oats": {"P009", "P010", "P011"}, "masala": {"P011"},
    "serum": {"P012", "P013"}, "hair gel": {"P014"}, "deodorant": {"P015"}, "hair cream": {"P016"},
    "honey": {"P019"}, "peanut butter": {"P020"},
}

PACK_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(ml|litre|kg|g)(?![a-z])")
COUNT_RE = re.compile(r"(?<![\w.])(-?\d+(?:\.\d+)?)(?![\w.])")
SKU_RE = re.compile(r"(?<!\w)p\s?\d{3}(?!\w)")
CLAUSE_RE = re.compile(r"\s*(?:;|,\s+(?=[a-zA-Z\u0900-\u097f])|\s+(?:and|aur|और|અને|மற்றும்|আর)\s+)\s*", re.I)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text.casefold()).replace("’", "'").replace("–", "-")
    text = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)
    return re.sub(r"\s+", " ", text).strip()


def bare(text: str) -> str:
    return normalize(text).strip(" .!?,।॥")


def has(text: str, values) -> bool:
    return any(re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text) for value in values)


def tag(text: str, group: str) -> bool:
    return has(text, PHRASES[group])


def canonical(text: str) -> str:
    text = bare(text)
    text = re.sub(r"(?:पाज सोमिलि|पाज सोमिली|पाँच सौ मिली|पांच सौ मिली)\s+(?:लिटर|लीटर)", "500 ml", text)
    text = re.sub(r"(?:पान्सोएम\s+एल|पान्शोम\s+येल)", "500 ml", text)
    text = re.sub(r"(?<=\w)-(?=ml\b|litre\b|liter\b|kg\b|g\b)", " ", text)
    text = re.sub(r"(?<=\d)(?=[a-zA-Z])", " ", text)
    for target, variants in ALIASES.items():
        for variant in sorted(variants, key=len, reverse=True):
            text = re.sub(r"(?<!\w)" + re.escape(variant) + r"(?!\w)", target, text)
    text = re.sub(r"\b(\w+)[ -]+hundred\b", lambda m: str(DIGIT_WORDS[m[1]] * 100) if m[1] in DIGIT_WORDS else m[0], text)
    text = re.sub(r"(?<!\w)(?:पाज्सो|पाँचसौ|पांचसौ|पाँच्सो|पांच्सो|पान्चसो)(?!\w)", "500", text)
    text = re.sub(r"([\w\u0900-\u097f]+)\s+(?:sau|सौ)(?=\s|$)",
                  lambda m: str(DIGIT_WORDS[m[1]] * 100) if m[1] in DIGIT_WORDS else m[0], text)
    text = re.sub(r"\bhalf\s+(?:a\s+)?dozen\b|आधा दर्जन|aadha dozen", "6 pieces", text)
    text = re.sub(r"\b(?:a|one|ek)\s+dozen\b|एक दर्जन", "12 pieces", text)
    for tens in ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"):
        text = re.sub(rf"\b{tens}[ -](one|two|three|four|five|six|seven|eight|nine)\b",
                      lambda m: str(DIGIT_WORDS[tens] + DIGIT_WORDS[m[1]]), text)
    # "do" is also an English and Hinglish verb. Match it as a number only before a unit.
    text = re.sub(r"\bdo (?=pieces|box|dozen|litre|ml\b|kg\b|g\b)", "2 ", text)
    return re.sub(r"[^\s,;.?!:/()-]+", lambda m: str(DIGIT_WORDS.get(m[0], m[0])) if m[0] != "do" else m[0], text)


def explicit_language(text: str) -> str | None:
    words = bare(text)
    for language, names in LANGUAGE_NAMES.items():
        for name in names:
            if words == name or (
                has(words, (name,)) and has(words, ("speak", "switch", "please", "talk", "continue", "mein", "में",
                                                     "बोल", "बोलिए", "பேசுங்கள்", "માં", "বলুন"))
            ):
                return language
    return None


def affirmative(text: str) -> bool:
    words = bare(text).replace(",", " ")
    words = re.sub(r"\s+", " ", words)
    return words in YES or words in CONFIRM


def confirmation(text: str) -> bool:
    return affirmative(text)


def pick_language(text: str, current: str, recognised: str | None) -> str:
    if recognised in {"en", None} and current != "en":
        words = bare(text)
        english = has(words, ("actually", "can you", "please", "make", "i need", "i want", "instead", "how", "what", "thanks", "english"))
        hinglish = has(bare(text), ("haan", "ji", "bhej", "kar", "chahiye", "dijiye", "aur", "wala"))
        if english and words.isascii() and not hinglish:
            return "en"
    return recognised if recognised in LANGUAGE_NAMES and recognised != "en" else current


@dataclass(frozen=True)
class Request:
    candidates: tuple[str, ...]
    quantity: int | None = None
    unit: str = "pieces"
    family: bool = False
    pack: str | None = None
    invalid_number: bool = False
    increment: bool = False


def requests(text: str, products: dict[str, Product], focus: str | None = None,
             pending: tuple[str, ...] = ()) -> list[Request]:
    result = []
    for clause in CLAUSE_RE.split(canonical(text)):
        clause = clause.strip()
        if not clause:
            continue
        request = parse_request(clause, products, focus, pending)
        if (result and not request.family and request.quantity is not None and not request.invalid_number and
                result[-1].quantity is None and result[-1].family and
                (request.candidates == result[-1].candidates or not request.candidates)):
            previous = result.pop()
            request = Request(previous.candidates, request.quantity, request.unit, True, previous.pack,
                              increment=request.increment)
        if request.family or request.quantity is not None or request.invalid_number or request.unit == "box":
            result.append(request)
            if len(request.candidates) == 1:
                focus = request.candidates[0]
            pending = ()
    return result


def parse_request(clause: str, products: dict[str, Product], focus: str | None,
                  pending: tuple[str, ...]) -> Request:
    ids = [sku.replace(" ", "").upper() for sku in SKU_RE.findall(clause)]
    clause = SKU_RE.sub(" ", clause)
    found_brands = {p.brand.lower() for p in products.values() if has(clause, (p.brand.lower(),))}
    product_groups = [group for term, group in PRODUCT_TERMS.items() if has(clause, (term,))]
    family = bool(ids or found_brands or product_groups)
    result = set(products)
    if ids:
        result &= set(ids)
    if found_brands:
        result &= {p.sku for p in products.values() if p.brand.lower() in found_brands}
    for group in product_groups:
        result &= group
    if pending and not family:
        result &= set(pending)
    if not family and not pending and focus in products:
        result &= {p.sku for p in products.values() if p.name == products[focus].name}

    sizes = list(PACK_RE.finditer(clause))
    count_text = clause
    pack = None
    quantity = None
    unit = "box" if has(clause, ("box",)) else "pieces"
    invalid_number = False
    if sizes:
        # Pack size and total litres can occur in the same utterance. A catalogue size
        # is a pack when paired with a quantity or explicitly presented as the pack.
        def sku_for_size(match):
            return {sku for sku in result if products[sku].pack == f"{float(match[1]):g} {match[2]}"}
        selected = next((m for m in sizes if sku_for_size(m)), None)
        leftovers = PACK_RE.sub(" ", clause)
        leftover_count = COUNT_RE.search(leftovers)
        explicit_pack = any(has(clause, (v,)) for v in ("size", "wala", "वाला", "वाली", "के", "ka"))
        if selected and (leftover_count or len(sizes) > 1 or explicit_pack or selected[2] != "litre"
                         or tag(clause, "price") or tag(clause, "stock") or not tag(clause, "add") or selected[0].endswith("litre") and "pieces" in clause):
            pack = f"{float(selected[1]):g} {selected[2]}"
            result &= sku_for_size(selected)
            family = True
            count_text = clause[:selected.start()] + " " + clause[selected.end():]
        elif selected is None and (explicit_pack or leftover_count or sizes[0][2] != "litre"):
            family = True
            result.clear()
            pack = f"{float(sizes[0][1]):g} {sizes[0][2]}"
            count_text = leftovers
        volume = PACK_RE.search(count_text)
        if volume and volume[2] == "litre":
            amount = float(volume[1])
            quantity = int(amount) if amount.is_integer() else None
            invalid_number = not amount.is_integer()
            unit = "litres" if unit != "box" else unit
            # For volume requests, catalogue variant selection is deliberate.
            if focus in products and not family and not pending:
                result &= {p.sku for p in products.values() if p.name == products[focus].name}
            result &= {p.sku for p in products.values() if p.pack.endswith(" litre")}
            count_text = PACK_RE.sub(" ", count_text)
    if quantity is None and not invalid_number:
        numbers = COUNT_RE.findall(count_text)
        if len(numbers) > 1:
            invalid_number = True
        elif len(numbers) == 1:
            value = float(numbers[0])
            if value.is_integer() and abs(value) <= 1000000:
                quantity = int(value)
                if has(count_text, ("dozen",)):
                    quantity *= 12
            else:
                invalid_number = True
        elif has(count_text, ("dozen",)):
            quantity = 12
    if not ids and not found_brands and not product_groups and not pending and focus not in products:
        result.clear()
    if not family and not pending and focus in products and unit != "litres" and not sizes:
        result &= {focus}
    return Request(tuple(sorted(result)), quantity, unit, family, pack, invalid_number,
                   tag(clause, "increment") and not tag(clause, "replace"))


def callback_time(text: str, at: datetime) -> datetime | None:
    text = canonical(text)
    explicit_date = re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)
    if explicit_date:
        try:
            day = datetime.fromisoformat(explicit_date[0]).date()
        except ValueError:
            return None
        text = text.replace(explicit_date[0], "")
    else:
        day = at.date()
    tomorrow = has(text, ("tomorrow", "kal", "कल", "કાલે", "उद्या", "நாளை", "రేపు", "ನಾಳೆ", "നാളെ",
                          "আগামীকাল", "ଆସନ୍ତାକାଲି", "কাইলৈ"))
    today = has(text, ("today", "aaj", "आज", "આજે", "இன்று", "ఈరోజు", "আজ"))
    day += timedelta(days=int(tomorrow))
    text = re.sub(r"\b([ap])\s*\.\s*m\.?", r"\1m", text)
    text = re.sub(r"(?<=\d)\s+([ap])\s+m\b", r" \1m", text)
    if has(text, ("shaam", "sham", "शाम", "evening", "afternoon", "સાંજે", "மாலை", "সন্ধ্যা")):
        text += " pm"
    elif has(text, ("subah", "सुबह", "morning", "காலை")):
        text += " am"
    clock = re.search(r"(?<![\d-])(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text)
    if not clock and text.endswith((" am", " pm")):
        clock = re.search(r"(?<![\d-])(\d{1,2})(?::(\d{2}))?(?=\D*\s[ap]m$)", text)
    if not clock:
        clock = re.search(r"(?<![\d-])(\d{1,2}):(\d{2})(?!\d)", text)
    if not clock:
        clock = re.search(r"(?<![\d-])(?:at|after)\s+(1[3-9]|2[0-3])\b", text)
    if not clock:
        return None
    hour = int(clock[1])
    minute = int(clock[2] or 0) if clock.lastindex >= 2 else 0
    period = clock[3] if len(clock.groups()) == 3 and clock[3] else None
    if not period and text.endswith((" am", " pm")):
        period = text[-2:]
    if period:
        if not 1 <= hour <= 12:
            return None
        hour = (hour % 12) + (12 if period == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    when = datetime.combine(day, time(hour, minute), at.tzinfo)
    if has(text, ("after", "baad", "बाद")):
        when += timedelta(minutes=15)
    if when <= at:
        if today or tomorrow or explicit_date:
            return None
        when += timedelta(days=1)
    return when
