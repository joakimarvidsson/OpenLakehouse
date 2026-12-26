"""What happened to a company, as the item numbers of its reports of events (form 8-K) say it. The names are
those of the SEC in plain words. ``warning`` marks what is nearly always bad news."""

from __future__ import annotations

# number: (what happened, kind, warning)
EVENTS = {
    "1.01": ("Signed an important contract", "Business", False),
    "1.02": ("Ended an important contract", "Business", False),
    "1.03": ("Bankruptcy or receivership", "Trouble", True),
    "1.04": ("Mine safety: shutdowns and violations", "Trouble", True),
    "1.05": ("Serious cybersecurity incident", "Trouble", True),
    "2.01": ("Bought or sold a business", "Business", False),
    "2.02": ("Published results", "Results", False),
    "2.03": ("Took on a large debt", "Money", False),
    "2.04": ("A debt has to be paid earlier", "Trouble", True),
    "2.05": ("Costs of closing a business or of layoffs", "Trouble", True),
    "2.06": ("Wrote off a large value", "Trouble", True),
    "3.01": ("May lose its listing, or moves it to another exchange", "Governance", False),
    "3.02": ("Sold shares outside a public offer", "Money", False),
    "3.03": ("Changed the rights of shareholders", "Governance", False),
    "4.01": ("Changed its auditor", "Governance", False),
    "4.02": ("Earlier results can no longer be relied on", "Trouble", True),
    "5.01": ("Control of the company changed", "Governance", False),
    "5.02": ("Directors or top managers left or came", "Governance", False),
    "5.03": ("Changed its articles or its financial year", "Governance", False),
    "5.04": ("Stopped trading in an employee benefit plan", "Governance", False),
    "5.05": ("Changed its code of ethics", "Governance", False),
    "5.06": ("Is no longer a shell company", "Governance", False),
    "5.07": ("Shareholders voted", "Governance", False),
    "5.08": ("Shareholders can name directors", "Governance", False),
    "7.01": ("Told investors something (Regulation FD)", "News", False),
    "8.01": ("Other news", "News", False),
    "9.01": ("Attached documents", "Attachment", False),
}
