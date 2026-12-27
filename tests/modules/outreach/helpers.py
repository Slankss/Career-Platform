"""Outreach testleri için ortak kurulum yardımcıları."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.enums import CampaignStatus
from app.extensions import db
from app.models.company import Company, Contact
from app.models.outreach import Campaign, MailAccount, MailTemplate, OutreachMessage
from app.models.user import User
from app.modules.outreach import campaigns
from tests import factories


@dataclass
class World:
    """Bir kullanıcının hazır gönderim ortamı: hesap, şablon, şirketler ve kişiler."""

    user: User
    account: MailAccount
    template: MailTemplate
    companies: list[Company] = field(default_factory=list)
    contacts: list[Contact] = field(default_factory=list)


def make_world(user: User, companies: int = 3, *, daily_limit: int = 50, body: str | None = None) -> World:
    account = factories.make_mail_account(user, daily_limit=daily_limit, imap_host="imap.example.com")
    template = factories.make_mail_template(
        user,
        subject="{{sirket}} için başvuru",
        body=body or "Merhaba {{kisi}},\n\n{{sirket}} ile çalışmak isterim.",
        is_default=True,
    )
    world = World(user=user, account=account, template=template)
    for number in range(companies):
        company = factories.make_company(user, f"Şirket {number + 1}", domain=f"sirket{number + 1}.example")
        world.companies.append(company)
        world.contacts.append(factories.make_contact(company, f"ik@sirket{number + 1}.example"))
    return world


def make_campaign(world: World, *, start: bool = True, batch_size: int = 10, **selection: object) -> Campaign:
    """Dünyanın tüm şirketleri için kampanya kurar; `start=True` ise çalışır duruma alır."""
    campaign = campaigns.create_campaign(
        world.user.id,
        campaigns.CampaignInput(
            name="Deneme kampanyası",
            mail_account_id=world.account.id,
            template_id=world.template.id,
            interval_minutes=5,
            batch_size=batch_size,
        ),
        campaigns.Selection(**selection),  # type: ignore[arg-type]
    )
    if start:
        campaigns.start_campaign(world.user.id, campaign.id)
    return campaign


def messages(campaign: Campaign) -> list[OutreachMessage]:
    db.session.expire_all()
    return list(
        db.session.scalars(
            db.select(OutreachMessage)
            .where(OutreachMessage.campaign_id == campaign.id)
            .order_by(OutreachMessage.id)
        )
    )


def statuses(campaign: Campaign) -> list[str]:
    return [str(message.status) for message in messages(campaign)]


def reload(campaign: Campaign) -> Campaign:
    db.session.expire_all()
    fresh = db.session.get(Campaign, campaign.id)
    assert fresh is not None
    return fresh


def is_running(campaign: Campaign) -> bool:
    return reload(campaign).status == CampaignStatus.RUNNING
