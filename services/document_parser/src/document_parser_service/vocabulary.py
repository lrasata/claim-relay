"""The perils and damaged-item categories the document parser can report, with the
aliases the keyword extractor looks for. One list for every reader:

- extraction.py: keyword rules (the aliases);
- llm_extraction.py: the closed enums in the model's output schema (the canonical names);
- the coverage check's policies.json test: every covered peril must be one of these.

Plain data, no imports, so other packages can load this file by path.
"""

# Canonical peril -> regex alternatives (searched case-insensitively on word boundaries).
# English first, then German, French and Spanish, the languages claims arrive in.
PERILS = {
    "fire": [r"fire", r"blaze", r"smoke damage", r"brand", r"feuer", r"incendie", r"incendio"],
    "lightning": [r"lightning(?: strike)?", r"blitz(?:einschlag)?", r"foudre", r"rayo"],
    "storm": [r"storm", r"hail(?:storm)?", r"gale", r"windstorm", r"sturm", r"hagel", r"temp[eê]te", r"gr[eê]le", r"tormenta", r"granizo"],
    "flood": [r"flood(?:ing|ed)?", r"river (?:burst|overflowed)", r"hochwasser", r"[uü]berschwemmung", r"inondation", r"inundaci[oó]n"],
    "water_damage": [
        r"water damage", r"burst pipe", r"pipe (?:burst|leak)", r"leak(?:ing|ed)?", r"escape of water",
        r"wasserschaden", r"rohrbruch", r"d[eé]g[aâ]t des eaux", r"fuite d'eau", r"da[nñ]os? por agua", r"fuga de agua",
    ],
    "theft": [
        r"theft", r"stolen", r"burglary", r"break-in", r"broke in", r"diebstahl", r"einbruch", r"gestohlen",
        r"vol", r"vol[eé]e?s?", r"cambriolage", r"robo", r"robad[oa]s?",
    ],
    "vandalism": [r"vandal(?:ism|ised|ized)?", r"graffiti", r"sachbesch[aä]digung", r"vandalisme"],
    "glass_breakage": [r"glass breakage", r"broken (?:window|glass)", r"cracked (?:window|glass)", r"shattered", r"glasbruch", r"bris de glace"],
    "accidental_damage": [r"accidental(?:ly)? damage", r"accidentally", r"dropped", r"spilled", r"knocked over", r"versehentlich"],
    "earthquake": [r"earthquake", r"erdbeben", r"s[eé]isme", r"tremblement de terre", r"terremoto"],
}

DAMAGED_ITEMS = {
    "building": [r"ceiling", r"walls?", r"roof(?: tiles)?", r"plaster", r"facade", r"decke", r"dach", r"wand", r"plafond", r"toit", r"techo"],
    "flooring": [r"floor(?:ing|boards)?", r"parquet", r"carpet", r"laminate", r"tiles", r"boden", r"parkett", r"sol", r"moquette", r"suelo"],
    "furniture": [r"furniture", r"sofa", r"couch", r"wardrobe", r"table", r"chairs?", r"m[oö]bel", r"meubles?", r"canap[eé]", r"muebles?"],
    "electronics": [
        r"laptop", r"television", r"tv", r"smartphone", r"phone", r"camera", r"tablet", r"game console", r"computer",
        r"fernseher", r"ordinateur", r"t[eé]l[eé]vision", r"port[aá]til", r"televisor",
    ],
    "appliances": [r"washing machine", r"dishwasher", r"fridge", r"freezer", r"oven", r"waschmaschine", r"k[uü]hlschrank", r"lave-linge", r"lavadora"],
    "jewellery": [r"jewell?ery", r"ring", r"necklace", r"earrings", r"bracelet", r"watch", r"schmuck", r"bijoux", r"joyas"],
    "bicycle": [r"bicycle", r"e-bike", r"bike", r"fahrrad", r"v[eé]lo", r"bicicleta"],
    "clothing": [r"clothing", r"clothes", r"coat", r"jacket", r"kleidung", r"v[eê]tements", r"ropa"],
    "windows": [r"windows?", r"window pane", r"glass door", r"fenster", r"fen[eê]tres?", r"ventanas?"],
}

# Amounts are capped here: more is a parsing error, not a home insurance claim.
MAX_AMOUNT = 1_000_000
