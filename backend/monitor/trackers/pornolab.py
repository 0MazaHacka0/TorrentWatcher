from .base import TorrentPierTracker

PORNOLAB = TorrentPierTracker(
    key="pornolab",
    name="PornoLab",
    canonical_host="pornolab.net",
    topic_hosts=("pornolab.net", "www.pornolab.net"),
    # Assumption, unverified against a real PornoLab .torrent: announces live under pornolab.net
    # (bt*.pornolab.net). Operators can add domains in Settings -> Allowed domains.
    announce_domains=("pornolab.net",),
    auxiliary_domains=("retracker.local",),
    prowlarr_definitions=("pornolab",),
    url_example="https://pornolab.net/forum/viewtopic.php?t=1234567",
)
