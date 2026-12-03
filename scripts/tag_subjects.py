#!/usr/bin/env python3
"""
Subject tags for the /episodes and /plus search (search phase 1, 2026-12-03).

Runs after build_index.py and build_episode_files.py. For every episode in
episodes-index.json it reads that episode's own file (episodes/<slug>.json:
Title, Topic Line, chapter and core theme titles, theme text, intro) and adds
the specific subjects it is about (figures, cultures, traditions, concepts)
to the episode's "tags", next to the tags carried over from the old site.
The site's scorer gives a subject tag 7 points, so an episode ABOUT Greek
myth ranks for "greek" even when the word is not in its title.

Tagging rule: a subject is added only when the episode's title, topic line,
chapter titles or theme titles name it (worth at least 2 points there), and
its total, counting theme text and intro, reaches 3. Title or topic line 3
each, a chapter title 1 (cap 4), a theme title 1 (cap 3), each mention in
the theme text or intro 0.3 (cap 1.5). At most 8 subjects per episode.

Hand corrections go in data/subject-overrides.json:
  {"<slug>": {"add": ["subject"], "remove": ["subject"]}}
They win over the rule and over the old site's tags.

It also copies the tags into episodes/_corpus.json as "Subject Tags", which
the episode pages' Related episodes read.

Never fails the build: any error leaves the files as they were.
"""

import json
import os
import re
import sys

INDEX_PATH = "episodes-index.json"
EP_DIR = "episodes"
OVERRIDES_PATH = "data/subject-overrides.json"
THRESHOLD = 3.0
MAX_TAGS = 8

# subject -> patterns that earn it (regex, case-insensitive, whole word)
VOCAB = {
    # Myth, cultures and traditions
    'greek mythology': ['greek myth\\w*','zeus','apollo','athena','dionysus','hermes','kronos','cronus','prometheus','persephone','demeter','poseidon','hades','argonauts?','odysseus','odyssey','iliad','homer','olymp\\w+','titans?','medusa','perseus','heracles','hercules','orpheus','aphrodite','artemis','greek gods?'],
    'roman mythology': ['roman gods?','jupiter temple','saturnalia','bacchus','janus','romulus','remus','vesta\\w*','mithra\\w*'],
    'egyptian mythology': ['egypt\\w*','pharaohs?','kemet\\w*','osiris','isis','horus','set and horus','ra the sun','hieroglyph\\w*','pyramids?','sphinx','thoth','anubis'],
    'norse mythology': ['norse','odin','thor','loki','viking\\w*','valhalla','yggdrasil','runes?','asgard','ragnarok','freyja','eddas?'],
    'celtic and druid lore': ['celt\\w*','druid\\w*','irish myth\\w*','arthurian','king arthur','merlin','holy grail','grail'],
    'hindu and vedic tradition': ['vedic','vedas?','hindu\\w*','krishna','shiva','vishnu','brahma\\b','upanishad\\w*','bhagavad','yuga\\w*','kali yuga','ayurved\\w*','sanskrit'],
    'buddhism': ['buddh\\w*','zen\\b','dharma','nirvana','tibetan'],
    'taoism': ['tao\\b','taois\\w*','tao te ching','i ching','yin and yang','yin yang','qigong','chi\\b','qi\\b'],
    'mesopotamia': ['sumer\\w*','babylon\\w*','mesopotamia\\w*','gilgamesh','enki','enlil','anunnaki','marduk','tiamat','assyria\\w*','akkad\\w*'],
    'phoenicians': ['phoenicia\\w*','canaan\\w*','carthag\\w*','baal','tyre','punic'],
    'etruscans': ['etruscan\\w*','etruria'],
    'native american traditions': ['native american','indigenous american','lakota','hopi','cherokee','navajo','mound builders?','first nations'],
    'mesoamerica': ['maya\\b','mayan','aztec\\w*','olmec\\w*','inca\\w*','quetzalcoatl','teotihuacan'],
    'shamanism': ['shaman\\w*','ayahuasca','medicine journey','plant spirit\\w*'],
    'paganism': ['pagan\\w*','witchcraft','wicca\\w*','solstice','equinox','wheel of the year','beltane','samhain'],
    # Religion and scripture
    'bible': ['bible','biblical','scripture\\w*','old testament','new testament','genesis','exodus','torah','gospel\\w*','psalms?','book of revelation','revelation','apocalypse','apocrypha\\w*'],
    'jesus and christianity': ['jesus','christ\\b','christian\\w*','christianity','crucifixion','resurrection','the church','catholic\\w*','vatican','the cross'],
    'old testament figures': ['moses','noah','abraham','sarah','adam and eve','eve\\b','cain','abel','david and goliath','king david','solomon','samson','elijah','jacob','joseph and','exodus'],
    'judaism and kabbalah': ['kabbal\\w*','qabal\\w*','cabal\\w*','tree of life','jewish','judaism','hebrew','talmud','sefirot','zohar','jehovah','yahweh','yhwh'],
    'islam and sufism': ['islam\\w*','muslim','quran','koran','sufi\\w*','rumi','muhammad'],
    'gnosticism': ['gnostic\\w*','gnosis','sophia','demiurge','archons?','nag hammadi','pistis'],
    'lucifer and the devil': ['lucifer\\w*','satan\\w*','devil\\w*','demons?','demonic','baphomet'],
    'angels': ['angels?','angelic','archangels?','seraphim','cherubim','nephilim','watchers'],
    'religion': ['religions?','religious','theology','priesthood','priests?','dogma','organized religion'],
    # Sky and esoterica
    'astrotheology': ['astrotheolog\\w*','story in the stars','sun god','solar myth\\w*','sky clock','precession','great year','astral religion'],
    'astrology': ['astrolog\\w*','natal chart','birth chart','horoscopes?','houses of the zodiac','transits?','retrograde','rising sign','moon sign'],
    'zodiac': ['zodiac\\w*','aries','taurus','gemini','cancer season','leo\\b','virgo','libra','scorpio','sagittarius','capricorn','aquarius','pisces','ophiuchus','age of aquarius','age of pisces'],
    'planets': ['saturn\\w*','mercury','venus','mars\\b','jupiter','pluto','uranus','neptune','the moon','lunar','eclipse\\w*','solar eclipse'],
    'stars and constellations': ['constellations?','orion','sirius','polaris','pole star','pleiades','north star','big dipper','milky way','draco'],
    'tarot': ['tarot','major arcana','minor arcana','the fool card'],
    'divination': ['divination','oracle\\w*','i ching','runes?','augury','reading the cards','card reading'],
    'alchemy': ['alchem\\w*','philosopher.?s stone','hermetic\\w*','hermeticism','emerald tablet','hermes trismegistus','transmutation','magnum opus'],
    'occultism': ['occult\\w*','esoteric\\w*','mystery schools?','secret societ\\w*','freemason\\w*','masonic','rosicrucian\\w*','theosoph\\w*','blavatsky','crowley','golden dawn','ceremonial magic','magick'],
    'magic': ['magic\\b','magick','spells?','sigils?','word magic','spellcasting','ritual magic'],
    'gematria': ['gematria','numerolog\\w*','sacred numbers?','number codes?','cipher\\w*','pi code'],
    'sacred geometry': ['sacred geometry','flower of life','golden ratio','golden mean','phi\\b','platonic solids','vesica','geometry'],
    'symbolism': ['symbol\\w*','iconograph\\w*','allegor\\w*','emblems?'],
    'archetypes': ['archetyp\\w*','jung\\w*','collective unconscious','hero.?s journey','shadow work','the shadow'],
    'enneagram': ['enneagram'],
    'human design': ['human design'],
    'kundalini and chakras': ['kundalini','chakras?','third eye','pineal','crown chakra','root chakra','heart chakra','serpent power'],
    'serpent symbolism': ['serpents?','snakes?','dragons?','ouroboros','nagas?'],
    'cosmic egg': ['cosmic egg','world egg'],
    # Language
    'etymology': ['etymolog\\w*','word origins?','root words?','philolog\\w*','wordplay','word play','puns?','language of the birds','green language','phonetic\\w*','letters?','alphabets?'],
    'language': ['language\\w*','linguistic\\w*','grammar','legalese'],
    # History and alt history
    'alternative history': ['alternative history','alt history','hidden history','lost history','forbidden history','suppressed history','revisionis\\w*'],
    'tartaria': ['tartar\\w*','mud ?flood','old world','star forts?','world.?s fairs?','reset\\b','orphan trains?'],
    'new chronology': ['new chronology','fomenko','phantom time','chronolog\\w*','fake history','dating of history','astronomical dating'],
    'atlantis': ['atlantis','atlantean','lost continents?','lemuria\\w*'],
    'ancient civilizations': ['ancient civiliz\\w*','lost civiliz\\w*','megalith\\w*','stonehenge','gobekli','ancient builders?','antediluvian','before the flood','the flood','great flood','deluge'],
    'giants': ['giants?','nephilim'],
    'rome and the classical world': ['rome','roman empire','romans?','caesar','classical world','ancient rome','latin'],
    'medieval and renaissance': ['medieval','middle ages','renaissance','knights templar','templars?','crusades?','cathars?'],
    '19th century': ['19th century','1800s','nineteenth century','victorian','civil war'],
    'architecture': ['architect\\w*','cathedrals?','buildings?','domes?','monuments?'],
    'archaeology': ['archaeolog\\w*','artifacts?','excavat\\w*','ruins'],
    'flat earth': ['flat earth','level plane','globe earth','the globe','firmament','dome of the sky','ice wall','antarctica'],
    'cosmology': ['cosmolog\\w*','electric universe','plasma','big bang','heliocentr\\w*','geocentr\\w*','universe'],
    # Philosophy and mind
    'plato and greek philosophy': ['plato\\w*','socrat\\w*','aristotle','pythagora\\w*','allegory of the cave','the cave','timaeus','stoic\\w*','heraclitus','philosophers?'],
    'philosophy': ['philosoph\\w*','metaphysic\\w*','epistemolog\\w*','ontolog\\w*','free will','determinism','materialism'],
    'consciousness': ['consciousness','awareness','the mind','perception','non.?dual\\w*','the self','ego\\b','awakening'],
    'simulation theory': ['simulation\\w*','the matrix','holographic universe','hologram'],
    'synchronicity': ['synchronicit\\w*','coincidences?','signs and omens'],
    'dreams': ['dreams?','dreaming','lucid','sleep','nightmares?'],
    'psychedelics': ['psychedelic\\w*','entheogen\\w*','psilocybin','mushrooms?','dmt','lsd','ayahuasca','iboga\\w*','ketamine','mdma','peyote'],
    'meditation': ['meditat\\w*','mindfulness','breathwork','breath\\b','pranayama','stillness'],
    'psychology': ['psycholog\\w*','therapy','therapist','mental health','depression','anxiety','attachment'],
    'trauma': ['trauma\\w*','ptsd','abuse','grief','grieving','loss'],
    'death and afterlife': ['death','dying','afterlife','near.?death','nde','reincarnation','past lives?','the dead','ancestors?','souls?'],
    'free will': ['free will','determinism','fate','destiny','predestination'],
    'creativity': ['creativ\\w*','imagination','imaginal','making art','visionary art','artists?','flow states?'],
    'music': ['music\\w*','songs?','songwriting','musicians?','album','rap\\b','hip hop','guitar'],
    'film and pop culture': ['films?','movies?','cinema','moon knight','star wars','the matrix','tv shows?','television','hollywood','comics?','marvel','disney','video games?'],
    'manifestation': ['manifest\\w*','law of attraction','intention\\w*','neville goddard','abundance'],
    # Health
    'biofield tuning': ['biofield tuning','tuning forks?','biofield','the biofield','eileen mckusick'],
    'sound healing': ['sound healing','sound therapy','frequenc\\w*','vibration\\w*','cymatics','solfeggio','432','resonance','singing bowls?','sound bath'],
    'energy medicine': ['energy medicine','energy healing','reiki','life force','prana','orgone','ether\\b','aether','scalar','subtle energ\\w*','auras?'],
    'orgone and wilhelm reich': ['orgone','reich\\b','wilhelm reich'],
    'terrain theory': ['terrain','germ theory','virolog\\w*','viruses?','contagion','pleomorph\\w*','pasteur','bechamp','b.champ','exosomes?','koch.?s postulates'],
    'herbalism': ['herb\\w*','plant medicine','tinctures?','botanical\\w*','wildcraft\\w*','foraging','medicinal plants?'],
    'astro-herbalism': ['astro.?herbal\\w*','doctrine of signatures','planetary herbal\\w*'],
    'nutrition and diet': ['nutrition','diet\\w*','food\\b','foods','fasting','raw milk','carnivore','vegan\\w*','seed oils?','sugar','minerals?','salt','vitamins?'],
    'water': ['water','structured water','hydroglyph\\w*','hydration'],
    'pregnancy and birth': ['pregnan\\w*','childbirth','birth\\w*','midwi\\w*','placenta\\w*','postpartum','home birth','doula'],
    'vaccines and medical freedom': ['vaccin\\w*','covid\\w*','lockdowns?','pandemic','mandates?','big pharma','pharmaceutical\\w*','medical freedom','mrna'],
    'dentistry': ['dentist\\w*','dental','teeth','tooth','oral health','root canals?','fluoride'],
    'nervous system': ['nervous system','vagus','vagal','polyvagal','fight or flight','nervous'],
    'mind-body healing': ['mind.?body','emotions? and (?:the )?body','psychosomatic','german new medicine','gnm','symptoms?','dis.?ease','emotional roots?'],
    'crystals': ['crystals?','gemstones?','quartz','minerals? kingdom'],
    'cancer': ['cancer\\b(?! season)','tumou?rs?','oncolog\\w*','chemotherapy'],
    'yoga and movement': ['yoga','qigong','tai chi','martial arts?','movement practice','posture','fascia'],
    # Society, land, power
    'permaculture': ['permaculture','regenerative\\w*','gardening','gardens?','homestead\\w*','soil','compost\\w*','farming','farms?','biochar','fungi','mycelium','mushroom cultivation'],
    'sovereignty': ['sovereign\\w*','natural law','common law','straw ?man','strawman','birth certificates?','legal fiction','admiralty','maritime law','freedom'],
    'money and economics': ['money','debt','banking','banks?','federal reserve','economics?','crypto\\w*','bitcoin','gold standard','currency','inflation','taxes'],
    'technology and transhumanism': ['transhuman\\w*','artificial intelligence','\\bai\\b','robots?','technocra\\w*','surveillance','5g','smart phones?','internet','social media','digital id','cell towers?','emf'],
    'geoengineering': ['geoengineering','chemtrails?','contrails?','sun dimming','weather modification','cloud seeding','haarp','stratospheric aerosol'],
    'conspiracy culture': ['conspirac\\w*','conspiritual\\w*','psyops?','propaganda','mind control','mk.?ultra','cia\\b','controlled opposition','false flags?'],
    'secret societies': ['secret societ\\w*','freemason\\w*','masonic','illuminati','jesuits?','skull and bones','templars?','rosicrucian\\w*','priesthood'],
    'education and schooling': ['schools?\\b','schooling','education','homeschool\\w*','unschool\\w*','teachers?'],
    'parenting and family': ['parenting','parents?','children','kids','fatherhood','motherhood','family life','families','marriage'],
    'masculine and feminine': ['masculin\\w*','feminin\\w*','divine feminine','divine masculine','sacred feminine','goddess\\w*','men and women','gender'],
    'ufos and aliens': ['ufos?','uaps?','aliens?','extraterrestrial\\w*','abduct\\w*','roswell','disclosure'],
    'science and its critics': ['scientism','the science','scientific method','peer review','physics','quantum\\w*','tesla','einstein','walter russell','scientists?'],
}

RX = {k: re.compile(r"(?<![a-z0-9])(?:" + "|".join(p) + r")(?![a-z0-9])", re.I)
      for k, p in VOCAB.items()}


def titles(raw, keys=("title",)):
    try:
        parsed = json.loads(raw or "[]")
    except Exception:
        return []
    out = []
    for entry in parsed if isinstance(parsed, list) else []:
        if isinstance(entry, dict):
            for k in keys:
                if entry.get(k):
                    out.append(str(entry[k]))
                    break
        elif isinstance(entry, str):
            out.append(entry)
    return out


def subjects_for(title, f):
    topic = f.get("Topic Line") or ""
    chapters = titles(f.get("Chapters JSON")) + titles(f.get("Plus Chapters JSON"))
    themes = titles(f.get("Core Themes JSON")) + titles(f.get("Plus Core Themes JSON"))
    body = " ".join(titles(f.get("Core Themes JSON"), ("body", "text", "description")))
    body += " " + (f.get("Intro Paragraph 1") or "") + " " + (f.get("Intro Paragraph 2") or "")
    found = {}
    for subject, rx in RX.items():
        s = 0.0
        if rx.search(title or ""):
            s += 3
        if rx.search(topic):
            s += 3
        s += min(4, sum(1 for t in chapters if rx.search(t)))
        s += min(3, sum(1 for t in themes if rx.search(t)))
        named = s
        s += min(1.5, 0.3 * len(rx.findall(body)))
        if named >= 2 and s >= THRESHOLD:
            found[subject] = s
    return [k for k, _ in sorted(found.items(), key=lambda x: -x[1])[:MAX_TAGS]]


def main():
    with open(INDEX_PATH, encoding="utf-8") as fh:
        index = json.load(fh)
    overrides = {}
    if os.path.exists(OVERRIDES_PATH):
        with open(OVERRIDES_PATH, encoding="utf-8") as fh:
            overrides = {k: v for k, v in json.load(fh).items() if not k.startswith("_")}

    added = 0
    for e in index["episodes"]:
        path = os.path.join(EP_DIR, e["slug"] + ".json")
        f = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                f = json.load(fh).get("fields") or {}
        tags = list(e.get("tags") or [])
        seen = {t.lower() for t in tags}
        for s in subjects_for(e.get("title"), f):
            if s not in seen:
                tags.append(s)
                seen.add(s)
                added += 1
        o = overrides.get(e["slug"]) or {}
        drop = {t.lower() for t in o.get("remove") or []}
        tags = [t for t in tags if t.lower() not in drop]
        for t in o.get("add") or []:
            if t.lower() not in {x.lower() for x in tags}:
                tags.append(t)
        e["tags"] = tags

    with open(INDEX_PATH, "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, separators=(",", ":"))

    # The episode pages' Related episodes read the corpus, not the index:
    # give each corpus row the same tags as "Subject Tags" (2026-12-03).
    corpus_path = os.path.join(EP_DIR, "_corpus.json")
    if os.path.exists(corpus_path):
        tags_by_slug = {e["slug"]: e["tags"] for e in index["episodes"]}
        with open(corpus_path, encoding="utf-8") as fh:
            corpus = json.load(fh)
        for rec in corpus.get("records", []):
            f = rec.get("fields") or {}
            t = tags_by_slug.get(f.get("Slug"))
            if t:
                f["Subject Tags"] = t
        with open(corpus_path, "w", encoding="utf-8") as fh:
            json.dump(corpus, fh, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    tagged = sum(1 for e in index["episodes"] if e["tags"])
    print(f"Subject tags: {added} added, {tagged} of {len(index['episodes'])} episodes tagged")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # never take the index down
        print(f"Subject tagging skipped: {exc}", file=sys.stderr)
