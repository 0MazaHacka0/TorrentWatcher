from .base import TorrentPierTracker

PORNOLAB = TorrentPierTracker(
    key="pornolab",
    name="PornoLab",
    canonical_host="pornolab.net",
    topic_hosts=("pornolab.net", "www.pornolab.net"),
    # Announces live under plab.site (confirmed by the operator); the forum stays on pornolab.net.
    # Operators can add domains in Settings -> Allowed domains.
    announce_domains=("plab.site",),
    auxiliary_domains=("retracker.local",),
    prowlarr_definitions=("pornolab",),
    url_example="https://pornolab.net/forum/viewtopic.php?t=1234567",
)
