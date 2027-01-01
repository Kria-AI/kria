"""What the app says about generated transitions (KRI-1830), in English, Turkish and German."""

from __future__ import annotations

from app.services import cut_effects

_WORDS: dict[str, tuple[str, str, str]] = {
    # Which cut to use.
    "no_connection": (
        "These two shots have nothing in common to travel through. A normal cut works better here.",
        "Bu iki çekimin arasında geçiş kurulacak ortak bir şey yok. Burada normal kesme daha iyi.",
        "Diese zwei Aufnahmen haben nichts gemeinsam. Ein normaler Schnitt passt hier besser.",
    ),
    "connection": (
        "These two shots look alike enough to connect.",
        "Bu iki çekim birbirine bağlanacak kadar benziyor.",
        "Diese zwei Aufnahmen ähneln sich genug, um sie zu verbinden.",
    ),
    # What Kria saw when it looked at the shots (`services/transition_ideas.py`).
    "ideas": (
        "Kria looked at your shots. Pick an idea, or describe your own.",
        "Kria çekimlerine baktı. Bir fikir seç ya da kendininkini anlat.",
        "Kria hat sich deine Aufnahmen angesehen. Wähle eine Idee oder beschreibe deine eigene.",
    ),
    "no_ideas": (
        "Kria looked at your shots and found no cut where a transition beats the normal cut.",
        "Kria çekimlerine baktı ve geçişin normal kesmeden daha iyi olacağı bir yer bulamadı.",
        "Kria hat sich deine Aufnahmen angesehen. An keiner Stelle wäre ein Übergang besser als "
        "der normale Schnitt.",
    ),
    "no_cuts": (
        "There is no cut in this video that can hold a transition right now.",
        "Bu videoda şu anda geçiş sığacak bir kesme yok.",
        "In diesem Video gibt es gerade keinen Schnitt, auf den ein Übergang passt.",
    ),
    "ideas_unavailable": (
        "Kria can't look at your shots right now. You can still describe your own idea.",
        "Kria şu anda çekimlerine bakamıyor. Yine de kendi fikrini anlatabilirsin.",
        "Kria kann sich deine Aufnahmen gerade nicht ansehen. Du kannst trotzdem deine eigene "
        "Idee beschreiben.",
    ),
    "ideas_limit": (
        "Kria has looked at this video many times already. Pick one of the ideas, or describe "
        "your own.",
        "Kria bu videoya zaten birçok kez baktı. Fikirlerden birini seç ya da kendininkini anlat.",
        "Kria hat sich dieses Video schon oft angesehen. Wähle eine der Ideen oder beschreibe "
        "deine eigene.",
    ),
    "own_idea": ("Your idea", "Senin fikrin", "Deine Idee"),
    "idea_gone": (
        "The shots changed since this idea was written. Ask for new ideas.",
        "Bu fikir yazıldığından beri çekimler değişti. Yeni fikirler iste.",
        "Die Aufnahmen haben sich seit dieser Idee geändert. Frag nach neuen Ideen.",
    ),
    # The illustrated opening (`services/intro_ideas.py`).
    "intro_ideas": (
        "Kria looked at your video. Pick an opening, or describe your own.",
        "Kria videona baktı. Bir açılış seç ya da kendininkini anlat.",
        "Kria hat sich dein Video angesehen. Wähle eine Eröffnung oder beschreibe deine eigene.",
    ),
    "intro_no_ideas": (
        "Kria looked at your video and found no object that could open it. You can describe your "
        "own idea.",
        "Kria videona baktı ve onu açabilecek bir nesne bulamadı. Kendi fikrini anlatabilirsin.",
        "Kria hat sich dein Video angesehen und keinen passenden Gegenstand gefunden. Du kannst "
        "deine eigene Idee beschreiben.",
    ),
    # Ideas for the whole video (`services/visual_ideas.py`).
    "visual_ideas": (
        "Kria looked at your video. Pick an idea, or describe your own.",
        "Kria videona baktı. Bir fikir seç ya da kendininkini anlat.",
        "Kria hat sich dein Video angesehen. Wähle eine Idee oder beschreibe deine eigene.",
    ),
    "visual_no_ideas": (
        "Kria looked at your video and wouldn't change a shot. You can describe your own idea.",
        "Kria videona baktı ve hiçbir çekimi değiştirmezdi. Kendi fikrini anlatabilirsin.",
        "Kria hat sich dein Video angesehen und würde nichts ändern. Du kannst deine eigene "
        "Idee beschreiben.",
    ),
    "visual_no_shots": (
        "There is no shot in this video that Kria can change right now.",
        "Bu videoda Kria'nın şu anda değiştirebileceği bir çekim yok.",
        "In diesem Video gibt es gerade keine Aufnahme, die Kria ändern kann.",
    ),
    "intro_title": ("My story", "Hikayem", "Meine Geschichte"),
    "baked_motion": (
        "The camera movement is part of the clip. You can change its length, place, sound and "
        "titles, but a different movement needs a new version.",
        "Kamera hareketi klibin bir parçası. Süresini, yerini, sesini ve başlıkları "
        "değiştirebilirsin, ama başka bir hareket için yeni bir sürüm gerekir.",
        "Die Kamerabewegung gehört zum Clip. Länge, Platz, Ton und Titel kannst du ändern, "
        "eine andere Bewegung braucht eine neue Version.",
    ),
    # Why a version cannot be used, or is not made.
    "take_ends": (
        "This version does not start or end on your shots, so the normal cut stays.",
        "Bu sürüm senin çekimlerinle başlamıyor ya da bitmiyor, bu yüzden normal kesme kalıyor.",
        "Diese Version beginnt oder endet nicht auf deinen Aufnahmen. Der normale Schnitt bleibt.",
    ),
    "take_jump": (
        "This version jumps in the middle, so the normal cut stays.",
        "Bu sürümün ortasında bir atlama var, bu yüzden normal kesme kalıyor.",
        "Diese Version springt in der Mitte. Der normale Schnitt bleibt.",
    ),
    "take_hold": (
        "This version stands still in the middle, so the normal cut stays.",
        "Bu sürüm ortada donup kalıyor, bu yüzden normal kesme kalıyor.",
        "Diese Version bleibt in der Mitte stehen. Der normale Schnitt bleibt.",
    ),
    "take_words": (
        "This version shows writing that is not in your shots, so the normal cut stays.",
        "Bu sürümde çekimlerinde olmayan yazılar var, bu yüzden normal kesme kalıyor.",
        "Diese Version zeigt Schrift, die nicht in deinen Aufnahmen ist. "
        "Der normale Schnitt bleibt.",
    ),
    "take_faces": (
        "This version shows a face that is not in your shots, so the normal cut stays.",
        "Bu sürümde çekimlerinde olmayan bir yüz var, bu yüzden normal kesme kalıyor.",
        "Diese Version zeigt ein Gesicht, das nicht in deinen Aufnahmen ist. "
        "Der normale Schnitt bleibt.",
    ),
    "look_over": (
        "Kria could not check everything in this version. Look at faces and writing before you "
        "use it.",
        "Kria bu sürümdeki her şeyi kontrol edemedi. Kullanmadan önce yüzlere ve yazılara bak.",
        "Kria konnte nicht alles in dieser Version prüfen. Schau dir Gesichter und Schrift an, "
        "bevor du sie nutzt.",
    ),
    "take_removed": (
        "You removed this version from Visuals. Pick or make another one.",
        "Bu sürümü Görseller'den sildin. Başka bir sürüm seç ya da yenisini yap.",
        "Du hast diese Version aus den Visuals entfernt. Wähle oder erstelle eine andere.",
    ),
    "clip_failed": (
        "This version could not be made. The normal cut stays. You can try again.",
        "Bu sürüm hazırlanamadı. Normal kesme kalıyor. Yeniden deneyebilirsin.",
        "Diese Version konnte nicht erstellt werden. Der normale Schnitt bleibt. "
        "Du kannst es noch einmal versuchen.",
    ),
    "outcome_unknown": (
        "This version is late. It may still arrive.",
        "Bu sürüm gecikti. Yine de gelebilir.",
        "Diese Version verspätet sich. Sie kann noch ankommen.",
    ),
    "storage_failed": (
        "This version is made but could not be saved yet.",
        "Bu sürüm hazır ama henüz kaydedilemedi.",
        "Diese Version ist fertig, konnte aber noch nicht gespeichert werden.",
    ),
    # Why a request was refused.
    "unavailable": (
        "Kria cannot make transitions right now.",
        "Kria şu anda geçiş hazırlayamıyor.",
        "Kria kann gerade keine Übergänge erstellen.",
    ),
    "not_found": (
        "This transition is no longer in the video.",
        "Bu geçiş artık videoda yok.",
        "Dieser Übergang ist nicht mehr im Video.",
    ),
    "busy": (
        "Kria is working on this edit. Try again in a moment.",
        "Kria bu video üzerinde çalışıyor. Birazdan yeniden dene.",
        "Kria arbeitet gerade an diesem Video. Versuch es gleich noch mal.",
    ),
    "quote_changed": (
        "The edit has changed. Look at the ideas again before you make one.",
        "Video değişti. Bir şey yapmadan önce fikirlere yeniden bak.",
        "Das Video hat sich geändert. Sieh dir die Ideen noch einmal an.",
    ),
    "take_in_progress": (
        "A version is already being made here. Wait until it is ready.",
        "Burada zaten bir sürüm hazırlanıyor. Hazır olmasını bekle.",
        "Hier wird schon eine Version erstellt. Warte, bis sie fertig ist.",
    ),
    "too_long": (
        "A generated transition can be up to 3 seconds long. Make the effect shorter.",
        "Oluşturulan geçiş en fazla 3 saniye olabilir. Efekti kısalt.",
        "Ein generierter Übergang kann bis zu 3 Sekunden lang sein. Mach den Effekt kürzer.",
    ),
    "picture_unsupported": (
        "Kria cannot match this clip's look yet, so a transition would jump. "
        "Remove its filter or blurred background first.",
        "Kria bu klibin görünümünü henüz eşleştiremiyor, geçiş atlardı. "
        "Önce filtresini ya da bulanık arka planını kaldır.",
        "Kria kann das Aussehen dieses Clips noch nicht treffen, der Übergang würde springen. "
        "Entferne zuerst Filter oder unscharfen Hintergrund.",
    ),
    "picture_moving": (
        "A camera effect plays on this cut, so a transition would jump. Remove it first.",
        "Bu kesmede bir kamera efekti var, geçiş atlardı. Önce onu kaldır.",
        "Auf diesem Schnitt liegt ein Kameraeffekt, der Übergang würde springen. "
        "Entferne ihn zuerst.",
    ),
    "source_missing": (
        "Kria does not have one of these clips right now. Add it again, then try once more.",
        "Kria'da bu kliplerden biri şu anda yok. Onu yeniden ekleyip bir daha dene.",
        "Kria hat einen dieser Clips gerade nicht. Füge ihn neu hinzu und versuch es noch mal.",
    ),
    "source_unreadable": (
        "Kria could not open one of these clips. Try again, or pick another cut.",
        "Kria bu kliplerden birini açamadı. Yeniden dene ya da başka bir kesme seç.",
        "Kria konnte einen dieser Clips nicht öffnen. Versuch es noch mal oder wähle einen "
        "anderen Schnitt.",
    ),
    "idea_asks_for_words": (
        "Describe only the picture. Add titles and captions in the editor, where you can change "
        "them.",
        "Yalnızca görüntüyü anlat. Başlık ve altyazıları düzenleyicide ekle.",
        "Beschreibe nur das Bild. Titel und Untertitel fügst du im Editor hinzu.",
    ),
    "visuals_full": (
        "Your Visuals are full. Remove one, then try again.",
        "Görsellerin dolu. Birini silip yeniden dene.",
        "Deine Visuals sind voll. Entferne eins und versuch es noch mal.",
    ),
    "budget_unavailable": (
        "Kria cannot make transitions right now. Try again later.",
        "Kria şu anda geçiş hazırlayamıyor. Daha sonra yeniden dene.",
        "Kria kann gerade keine Übergänge erstellen. Versuch es später noch mal.",
    ),
    "consent_required": (
        "Allow generated media to make transitions.",
        "Geçiş hazırlamak için oluşturulan medyaya izin ver.",
        "Erlaube generierte Medien, um Übergänge zu erstellen.",
    ),
}


def _at_the_end(told: tuple[str, str, str]) -> tuple[str, str, str]:
    en, tr, de = told
    tr = tr.replace("normal kesme", "özgün son").replace("Normal kesme", "Özgün son")
    de = de.replace("Der normale Schnitt", "Das ursprüngliche Ende")
    return en.replace("normal cut", "original end"), tr, de


# The same answers about the end of the video (KRI-1831).
_LOOP_WORDS = {
    code: _at_the_end(told)
    for code, told in _WORDS.items()
    if code.startswith("take_") or code == "clip_failed"
} | {
    "no_connection": (
        "The last and the first shot have nothing in common to travel through. The original end "
        "works better here.",
        "Son ve ilk çekimin arasında geçiş kurulacak ortak bir şey yok. Burada özgün son daha iyi.",
        "Die letzte und die erste Aufnahme haben nichts gemeinsam. Das ursprüngliche Ende passt "
        "hier besser.",
    ),
    "take_stale": (
        "The first or the last picture changed. Make the loop again to use it.",
        "İlk ya da son görüntü değişti. Kullanmak için döngüyü yeniden oluştur.",
        "Das erste oder letzte Bild hat sich geändert. Erstelle die Schleife neu.",
    ),
    "not_supported": (
        "This video can't show the loop right now, so it keeps its original end.",
        "Bu video şu anda döngüyü gösteremiyor, bu yüzden özgün sonunu koruyor.",
        "Dieses Video kann die Schleife gerade nicht zeigen und behält sein ursprüngliches Ende.",
    ),
}


def loop_words(code: str, language: str | None) -> str:
    told = _LOOP_WORDS.get(code)
    if told is None:
        return words(code, language)
    return {"tr": told[1], "de": told[2]}.get(language or "en", told[0])


def words(code: str, language: str | None) -> str:
    if code not in _WORDS:
        return cut_effects.words(code, language)
    en, tr, de = _WORDS[code]
    return {"tr": tr, "de": de}.get(language or "en", en)


class TransitionRefused(ValueError):
    """``code`` is stable: a key of `_WORDS` here or in `cut_effects`."""

    def __init__(self, code: str, language: str | None = None) -> None:
        self.code, self.message = code, words(code, language)
        super().__init__(self.message)


class ClipUnavailable(TransitionRefused):
    """The stored file of one clip is gone (``source_missing``) or does not open."""

    def __init__(self, code: str, language: str | None, media_id: str) -> None:
        super().__init__(code, language)
        self.media_id = media_id
