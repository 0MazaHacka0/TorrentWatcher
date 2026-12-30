from .base import TorrentPierTracker

RUTRACKER = TorrentPierTracker(
    key="rutracker",
    name="RuTracker",
    canonical_host="rutracker.org",
    topic_hosts=("rutracker.org", "www.rutracker.org", "rutracker.net", "rutracker.nl"),
    # Authoritative announce domains (bt.t-ru.org, bt2.t-ru.org, ...): they decide registration status.
    announce_domains=("t-ru.org",),
    # RuTracker embeds retracker.local next to bt*.t-ru.org; permitted, never decides status.
    auxiliary_domains=("retracker.local",),
    prowlarr_definitions=("rutracker",),
    url_example="https://rutracker.org/forum/viewtopic.php?t=1234567",
)
