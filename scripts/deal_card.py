#!/usr/bin/env python3
"""Boarding-pass style Flight Deal Card renderer (100% local, zero paid credits).

Generates Zomunk-inspired horizontal boarding-pass JPEG cards via SVG -> qlmanage -> sips,
with curated vintage duotone travel-poster artwork for major destinations, plus Telegram
`sendPhoto` delivery with caption & clickable booking link.
"""

from __future__ import annotations

import html
import json
import subprocess
import uuid
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

CARDS_DIR = Path.home() / ".local" / "share" / "india-flight-tracker" / "cards"

# Destination metadata: (city_name, country, flag, tagline, palette_theme)
DEST_META: dict[str, tuple[str, str, str, str, str]] = {
    "DXB": ("Dubai", "UAE", "🇦🇪", "Skyscraper views from the Burj Khalifa, desert safaris and golden souks.", "dubai"),
    "AUH": ("Abu Dhabi", "UAE", "🇦🇪", "Grand Mosque marble domes, Louvre Abu Dhabi and desert dunes.", "dubai"),
    "DOH": ("Doha", "Qatar", "🇶🇦", "Desert skylines, Souq Waqif lanterns and Corniche sunsets.", "dubai"),
    "FCO": ("Rome", "Italy", "🇮🇹", "Ancient ruins, cobblestone piazzas, espresso bars and golden Tiber evenings.", "rome"),
    "MXP": ("Milan", "Italy", "🇮🇹", "Gothic spires, fashion arcades and day trips to Lake Como.", "rome"),
    "SIN": ("Singapore", "Singapore", "🇸🇬", "Gardens by the Bay, hawker feasts and glittering Marina Bay nights.", "singapore"),
    "BKK": ("Bangkok", "Thailand", "🇹🇭", "Golden temples, night markets, rooftop bars and street food heaven.", "bangkok"),
    "HKT": ("Phuket", "Thailand", "🇹🇭", "Turquoise bays, limestone islands and breezy Andaman sunsets.", "bali"),
    "KUL": ("Kuala Lumpur", "Malaysia", "🇲🇾", "Petronas Towers skyline, night hawkers and lush Batu Caves.", "kuala"),
    "CMB": ("Colombo", "Sri Lanka", "🇱🇰", "Oceanfront promenades, tea-country escapes and spice-rich coasts.", "colombo"),
    "HAN": ("Hanoi", "Vietnam", "🇻🇳", "Old Quarter cafés, misty limestone bays and sizzling pho mornings.", "hanoi"),
    "SGN": ("Ho Chi Minh", "Vietnam", "🇻🇳", "Lantern alleys, buzzing rooftop cafés and Mekong Delta cruises.", "hanoi"),
    "DAD": ("Da Nang", "Vietnam", "🇻🇳", "Golden Bridge views, marble mountains and quiet palm beaches.", "bali"),
    "DPS": ("Bali", "Indonesia", "🇮🇩", "Temple sunsets, emerald rice terraces and tranquil island mornings.", "bali"),
    "NRT": ("Tokyo", "Japan", "🇯🇵", "Neon skylines, serene shrines, ramen counters and cherry blossoms.", "tokyo"),
    "HND": ("Tokyo", "Japan", "🇯🇵", "Mt. Fuji views, Shibuya lights, sushi markets and quiet garden lanes.", "tokyo"),
    "KIX": ("Osaka", "Japan", "🇯🇵", "Historic castles, Dotonbori street eats and easy trips to Kyoto.", "tokyo"),
    "ICN": ("Seoul", "South Korea", "🇰🇷", "Palace courtyards, K-food markets and vibrant Hangang evenings.", "tokyo"),
    "HKG": ("Hong Kong", "Hong Kong", "🇭🇰", "Victoria Peak vistas, harbour ferries and late-night dim sum.", "singapore"),
    "LHR": ("London", "UK", "🇬🇧", "Thames landmarks, free museums, West End shows and historic pubs.", "london"),
    "CDG": ("Paris", "France", "🇫🇷", "Eiffel Tower evenings, riverside cafés and timeless art galleries.", "paris"),
    "FRA": ("Frankfurt", "Germany", "🇩🇪", "Historic Römerberg squares and easy rail hops across Europe.", "europe"),
    "AMS": ("Amsterdam", "Netherlands", "🇳🇱", "Canal-side bridges, cycling lanes and golden-hour bike rides.", "europe"),
    "ZRH": ("Zurich", "Switzerland", "🇨🇭", "Alpine lakefront views, old-town alleys and scenic Swiss rail.", "europe"),
    "IST": ("Istanbul", "Turkey", "🇹🇷", "Bosphorus ferries, spice bazaars and grand Ottoman domes.", "rome"),
    "MLE": ("Maldives", "Maldives", "🇲🇻", "Overwater lagoons, coral reefs and postcard sunset skies.", "colombo"),
    "GOX": ("Goa", "India", "🇮🇳", "Sunlit beaches, coastal cafés and laid-back Konkan evenings.", "colombo"),
    "GOI": ("Goa", "India", "🇮🇳", "Golden sands, Latin Quarter lanes and relaxed seaside shacks.", "colombo"),
    "COK": ("Kochi", "India", "🇮🇳", "Backwater sunsets, spice markets and historic Fort Kochi cafés.", "colombo"),
    "DEL": ("New Delhi", "India", "🇮🇳", "Grand boulevards, Mughal heritage and legendary street food.", "rome"),
    "BOM": ("Mumbai", "India", "🇮🇳", "Marine Drive breezes, heritage arches and nonstop city energy.", "dubai"),
}

INDIAN_CITY_NAMES: dict[str, str] = {
    "BLR": "Bengaluru",
    "MAA": "Chennai",
    "HYD": "Hyderabad",
    "BOM": "Mumbai",
    "DEL": "Delhi",
    "COK": "Kochi",
    "CCU": "Kolkata",
    "PNQ": "Pune",
    "AMD": "Ahmedabad",
    "GOI": "Goa",
    "GOX": "Goa",
    "TRV": "Thiruvananthapuram",
    "JAI": "Jaipur",
    "LKO": "Lucknow",
    "ATQ": "Amritsar",
    "IXC": "Chandigarh",
    "GAU": "Guwahati",
}


def fmt_inr(amount: float | None, currency: str = "INR") -> str:
    if amount is None:
        return "N/A"
    if currency.upper() != "INR":
        return f"{currency.upper()} {amount:,.0f}"
    n = int(round(amount))
    s = str(abs(n))
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        formatted = ",".join(groups) + "," + last3
    else:
        formatted = s
    return f"₹{formatted}"


def _art_svg(theme: str) -> str:
    """Curated vintage editorial travel-poster SVG illustrations (376x540 slot)."""
    if theme == "dubai":
        return """
        <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#C89B6E"/><stop offset="55%" stop-color="#E7C8A0"/><stop offset="100%" stop-color="#F3E2C7"/></linearGradient></defs>
        <rect x="0" y="0" width="376" height="540" fill="url(#sky)"/>
        <circle cx="290" cy="128" r="48" fill="#FFF3DC" opacity="0.55"/>
        <!-- Burj Khalifa silhouette -->
        <path d="M180 42 L183 125 L191 125 L193 175 L200 175 L202 232 L210 232 L213 305 L224 305 L228 430 L132 430 L136 305 L147 305 L150 232 L158 232 L160 175 L167 175 L169 125 L177 125 Z" fill="#6F5137"/>
        <path d="M180 42 L183 125 L191 125 L193 175 L200 175 L202 232 L210 232 L213 305 L224 305 L228 430 L180 430 Z" fill="#8C6A4A"/>
        <!-- Flanking skyline -->
        <rect x="34" y="310" width="44" height="120" fill="#8D6E52"/>
        <polygon points="88,430 88,262 118,295 118,430" fill="#5D422C"/>
        <rect x="248" y="292" width="38" height="138" fill="#5D422C"/>
        <path d="M298 430 L298 258 L328 242 L338 258 L338 430 Z" fill="#7D5E43"/>
        <rect x="346" y="328" width="30" height="102" fill="#9A7B5D"/>
        <!-- Water reflection band -->
        <rect x="0" y="430" width="376" height="110" fill="#D5B792"/>
        <path d="M0 456 Q95 446 188 456 T376 456 L376 540 L0 540 Z" fill="#B6916B" opacity="0.55"/>
        <rect x="166" y="430" width="28" height="92" fill="#8C6A4A" opacity="0.28"/>
        """
    if theme == "rome":
        return """
        <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#D4D8C1"/><stop offset="65%" stop-color="#ECE8CF"/><stop offset="100%" stop-color="#E2DBC0"/></linearGradient></defs>
        <rect width="376" height="540" fill="url(#sky)"/>
        <circle cx="110" cy="185" r="76" fill="#F8F5E3" opacity="0.72"/>
        <!-- Castel / Colosseum cylinder -->
        <rect x="134" y="232" width="198" height="128" fill="#958F79"/>
        <rect x="160" y="182" width="146" height="54" fill="#A7A089"/>
        <rect x="198" y="148" width="70" height="36" fill="#87816C"/>
        <rect x="122" y="232" width="222" height="12" fill="#6F6956"/>
        <!-- Arches -->
        <rect x="150" y="270" width="22" height="36" rx="11" fill="#5D5A4A"/>
        <rect x="188" y="270" width="22" height="36" rx="11" fill="#5D5A4A"/>
        <rect x="226" y="270" width="22" height="36" rx="11" fill="#5D5A4A"/>
        <rect x="264" y="270" width="22" height="36" rx="11" fill="#5D5A4A"/>
        <!-- Bridge -->
        <path d="M0 326 L376 356 L376 420 L0 420 Z" fill="#B6AF95"/>
        <path d="M26 420 A48 48 0 0 1 122 420 Z" fill="#687266"/>
        <path d="M148 420 A48 48 0 0 1 244 420 Z" fill="#687266"/>
        <path d="M270 420 A48 48 0 0 1 366 420 Z" fill="#687266"/>
        <!-- Tiber reflection -->
        <rect x="0" y="420" width="376" height="120" fill="#8B9889"/>
        <rect x="0" y="468" width="376" height="72" fill="#707E70" opacity="0.5"/>
        """
    if theme == "singapore":
        return """
        <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#1E4D6B"/><stop offset="60%" stop-color="#5B9AA9"/><stop offset="100%" stop-color="#CBE2E4"/></linearGradient></defs>
        <rect width="376" height="540" fill="url(#sky)"/>
        <circle cx="286" cy="120" r="44" fill="#FDE6B8" opacity="0.72"/>
        <!-- Marina Bay Sands 3 towers + skypark -->
        <rect x="64" y="200" width="38" height="220" fill="#17384D"/>
        <rect x="134" y="192" width="38" height="228" fill="#1F4A64"/>
        <rect x="204" y="202" width="38" height="218" fill="#17384D"/>
        <path d="M36 196 Q156 168 300 184 L292 204 Q156 192 42 208 Z" fill="#0F2636"/>
        <!-- Supertrees -->
        <path d="M286 420 L292 315 M292 315 L260 296 M292 315 L326 296" stroke="#1E5F57" stroke-width="10" stroke-linecap="round"/>
        <ellipse cx="292" cy="296" rx="46" ry="14" fill="#2A7A6F"/>
        <!-- Bay water -->
        <rect x="0" y="420" width="376" height="120" fill="#1F566E"/>
        <rect x="64" y="424" width="38" height="80" fill="#0F2636" opacity="0.28"/>
        <rect x="134" y="424" width="38" height="90" fill="#0F2636" opacity="0.28"/>
        <rect x="204" y="424" width="38" height="75" fill="#0F2636" opacity="0.28"/>
        """
    if theme == "bangkok":
        return """
        <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#D77B4A"/><stop offset="55%" stop-color="#F1B878"/><stop offset="100%" stop-color="#FAE3B4"/></linearGradient></defs>
        <rect width="376" height="540" fill="url(#sky)"/>
        <circle cx="188" cy="186" r="78" fill="#FFF3CE" opacity="0.65"/>
        <!-- Wat Arun inspired golden-sienna spire -->
        <polygon points="188,82 208,210 168,210" fill="#7D412A"/>
        <polygon points="188,162 226,282 150,282" fill="#9A5335"/>
        <polygon points="188,242 262,424 114,424" fill="#6F3722"/>
        <!-- Side prangs -->
        <polygon points="94,254 118,424 70,424" fill="#8C4930"/>
        <polygon points="282,254 306,424 258,424" fill="#8C4930"/>
        <rect x="0" y="424" width="376" height="116" fill="#5A3327"/>
        <ellipse cx="188" cy="462" rx="92" ry="10" fill="#F1B878" opacity="0.45"/>
        """
    if theme == "tokyo":
        return """
        <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#C8B2B8"/><stop offset="55%" stop-color="#F0D2CE"/><stop offset="100%" stop-color="#FAF0EA"/></linearGradient></defs>
        <rect width="376" height="540" fill="url(#sky)"/>
        <circle cx="188" cy="158" r="68" fill="#C94545" opacity="0.82"/>
        <!-- Mt Fuji -->
        <polygon points="188,196 376,432 0,432" fill="#465368"/>
        <path d="M188 196 L236 256 L216 248 L200 264 L188 248 L172 262 L156 246 L140 256 Z" fill="#FFFFFF"/>
        <!-- Pagoda foreground right -->
        <polygon points="296,170 302,216 290,216" fill="#2A2D38"/>
        <rect x="272" y="216" width="48" height="16" fill="#8C3434"/>
        <rect x="264" y="264" width="64" height="16" fill="#8C3434"/>
        <rect x="256" y="314" width="80" height="16" fill="#8C3434"/>
        <rect x="278" y="232" width="36" height="196" fill="#322C33"/>
        <rect x="0" y="428" width="376" height="112" fill="#2E3647"/>
        """
    if theme in ("colombo", "bali", "hanoi"):
        sky_a, sky_b, water, hill = {
            "colombo": ("#4A90A4", "#CBE6E1", "#20596B", "#1A434E"),
            "bali": ("#C7745B", "#F2C79A", "#3F5961", "#2D3E43"),
            "hanoi": ("#7A9B96", "#DCE7DF", "#476963", "#36524D"),
        }[theme]
        return f"""
        <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="{sky_a}"/><stop offset="100%" stop-color="{sky_b}"/></linearGradient></defs>
        <rect width="376" height="540" fill="url(#sky)"/>
        <circle cx="238" cy="186" r="64" fill="#FFF7DF" opacity="0.65"/>
        <!-- Layered coastal hills / limestone karsts -->
        <path d="M0 370 Q76 260 156 340 T312 310 L376 340 L376 426 L0 426 Z" fill="{hill}" opacity="0.62"/>
        <path d="M0 400 Q120 315 246 378 T376 368 L376 426 L0 426 Z" fill="{hill}"/>
        <!-- Palm tree silhouette -->
        <path d="M76 436 Q84 310 120 222" fill="none" stroke="#1E2C2E" stroke-width="11" stroke-linecap="round"/>
        <path d="M120 222 Q64 202 36 244 M120 222 Q94 176 58 176 M120 222 Q168 192 198 228 M120 222 Q164 224 182 266" fill="none" stroke="#1E2C2E" stroke-width="8" stroke-linecap="round"/>
        <rect x="0" y="424" width="376" height="116" fill="{water}"/>
        <rect x="190" y="452" width="96" height="8" rx="4" fill="#FFF7DF" opacity="0.35"/>
        """
    if theme in ("london", "paris", "kuala", "europe"):
        return """
        <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#3C5A78"/><stop offset="65%" stop-color="#8FAAC2"/><stop offset="100%" stop-color="#D9E2EA"/></linearGradient></defs>
        <rect width="376" height="540" fill="url(#sky)"/>
        <circle cx="118" cy="148" r="48" fill="#FBF6E8" opacity="0.7"/>
        <!-- Iconic tower spire -->
        <path d="M188 76 L204 196 L246 350 L292 426 L236 426 L188 330 L140 426 L84 426 L130 350 L172 196 Z" fill="#2A3E52"/>
        <path d="M150 320 L226 320 L226 336 L150 336 Z" fill="#1D2D3D"/>
        <rect x="0" y="424" width="376" height="116" fill="#263B4F"/>
        """
    return """
    <defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#224B6E"/><stop offset="65%" stop-color="#6FA3B8"/><stop offset="100%" stop-color="#DCE8EC"/></linearGradient></defs>
    <rect width="376" height="540" fill="url(#sky)"/>
    <circle cx="248" cy="164" r="56" fill="#FFF4D8" opacity="0.72"/>
    <path d="M0 370 Q110 264 218 338 T376 312 L376 426 L0 426 Z" fill="#20455F" opacity="0.65"/>
    <rect x="0" y="424" width="376" height="116" fill="#173449"/>
    """


def render_deal_card(deal: dict[str, Any], out_path: Path | None = None) -> Path:
    """Render a Zomunk-inspired boarding-pass JPEG card (1200x600) locally."""
    CARDS_DIR.mkdir(parents=True, exist_ok=True)
    origin = deal["origin"].upper()
    dest = deal["destination_iata"].upper() if deal.get("destination_iata") else deal["destination"].upper()
    meta = DEST_META.get(dest, (deal.get("city_name") or dest, deal.get("country") or "", "✈️", "", "default"))
    city_name = deal.get("city_name") or meta[0]
    theme = meta[4]
    origin_city = INDIAN_CITY_NAMES.get(origin, origin)

    price_str = html.escape(fmt_inr(deal["price"], deal.get("currency", "INR")))
    usual_price = deal.get("usual_price")
    usual_str = html.escape(fmt_inr(usual_price, deal.get("currency", "INR"))) if usual_price else "—"
    cabin_label = html.escape(str(deal.get("cabin", "Economy")).replace("-", " ").title())
    is_alt = bool(deal.get("is_alt_airport"))
    badge_text = html.escape(f"ALT DEAL · SAVE {fmt_inr(deal.get('net_savings'), deal.get('currency', 'INR'))}") if is_alt else html.escape(f"{origin} → {dest}")
    badge_color = "#059669" if is_alt else "#475569"
    badge_bg = "#ECFDF5" if is_alt else "#F1F5F9"
    verdict = html.escape(str(deal.get("verdict") or "GREAT DEAL"))
    dates_text = html.escape(f"{deal.get('depart_date', '')} ⇄ {deal.get('return_date', '')}" if deal.get("return_date") else f"{deal.get('depart_date', '')} (one-way)")
    airline_txt = html.escape(f"{deal.get('airline') or ''} · {'Direct' if deal.get('stops') == 0 else str(deal.get('stops', 1)) + ' stop'}")
    font_size = 78 if len(city_name) <= 8 else (64 if len(city_name) <= 12 else 52)

    home_label = html.escape(f"{(deal.get('home_airport') or origin).upper()} RADAR")
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 1200" width="1200" height="1200">
  <defs>
    <filter id="cardShadow" x="-5%" y="-5%" width="110%" height="115%">
      <feDropShadow dx="0" dy="10" stdDeviation="16" flood-color="#0F172A" flood-opacity="0.14"/>
    </filter>
    <clipPath id="artClip">
      <rect x="794" y="30" width="376" height="540" rx="20"/>
    </clipPath>
    <mask id="ticketMask">
      <rect x="24" y="24" width="1152" height="552" rx="34" fill="#FFFFFF"/>
      <circle cx="776" cy="24" r="22" fill="#000000"/>
      <circle cx="776" cy="576" r="22" fill="#000000"/>
    </mask>
  </defs>

  <!-- Full square canvas so qlmanage never clips horizontal art; cropped to 1200x600 after render -->
  <rect width="1200" height="1200" fill="#ECEAE4"/>
  <g transform="translate(0, 300)">

  <!-- White rounded boarding-pass body with top/bottom ticket notches -->
  <g filter="url(#cardShadow)">
    <rect x="24" y="24" width="1152" height="552" rx="34" fill="#FFFFFF" mask="url(#ticketMask)"/>
  </g>

  <!-- Brand header (top-left) -->
  <g transform="translate(80, 74)">
    <circle cx="24" cy="24" r="24" fill="#0A1B33"/>
    <circle cx="24" cy="24" r="18" fill="none" stroke="#22E5A0" stroke-width="2" stroke-opacity="0.7"/>
    <path d="M24 11 L29 24 L37 30 L24 27 L11 30 L19 24 Z" fill="#FFFFFF" transform="rotate(35 24 24)"/>
    <circle cx="33" cy="14" r="3.5" fill="#4ADE80"/>
    <text x="64" y="32" font-family="Helvetica Neue, Arial, sans-serif" font-size="25" font-weight="800" fill="#0F172A" letter-spacing="1.2">{home_label}</text>
  </g>

  <!-- Route / Alt-deal pill (top-right of left panel) -->
  <g>
    <rect x="{744 - max(128, len(badge_text) * 11 + 28)}" y="78" width="{max(128, len(badge_text) * 11 + 28)}" height="40" rx="20" fill="{badge_bg}"/>
    <text x="{744 - max(128, len(badge_text) * 11 + 28) / 2}" y="104" text-anchor="middle" font-family="SF Mono, Menlo, monospace" font-size="16" font-weight="700" fill="{badge_color}" letter-spacing="0.8">{badge_text}</text>
  </g>

  <!-- Origin subtitle + Bold Destination City -->
  <text x="82" y="246" font-family="Helvetica Neue, Arial, sans-serif" font-size="27" font-weight="500" fill="#64748B">{html.escape(origin_city)} to</text>
  <text x="80" y="330" font-family="Helvetica Neue, Arial, sans-serif" font-size="{font_size}" font-weight="900" fill="#0A0F1A" letter-spacing="-2">{html.escape(city_name)}</text>

  <!-- Subtle date + airline line -->
  <text x="82" y="376" font-family="Helvetica Neue, Arial, sans-serif" font-size="20" font-weight="500" fill="#475569">{dates_text}  ·  {airline_txt}</text>

  <!-- Bottom 3-column fare strip (exact boarding-pass feel!) -->
  <line x1="80" y1="416" x2="736" y2="416" stroke="#E2E8F0" stroke-width="2"/>

  <text x="80" y="454" font-family="Helvetica Neue, Arial, sans-serif" font-size="16" font-weight="700" fill="#94A3B8" letter-spacing="1.4">FARE FROM</text>
  <text x="80" y="512" font-family="Helvetica Neue, Arial, sans-serif" font-size="44" font-weight="900" fill="#0A0F1A" letter-spacing="-1">{price_str}</text>

  <text x="358" y="454" font-family="Helvetica Neue, Arial, sans-serif" font-size="16" font-weight="700" fill="#94A3B8" letter-spacing="1.4">USUALLY</text>
  <text x="358" y="506" font-family="Helvetica Neue, Arial, sans-serif" font-size="28" font-weight="600" fill="#64748B" text-decoration="line-through">{usual_str}</text>

  <text x="546" y="454" font-family="Helvetica Neue, Arial, sans-serif" font-size="16" font-weight="700" fill="#94A3B8" letter-spacing="1.4">CLASS</text>
  <text x="546" y="506" font-family="Helvetica Neue, Arial, sans-serif" font-size="26" font-weight="800" fill="#0F172A">{cabin_label}</text>

  <!-- Subtle dashed tear line inside ticket notches -->
  <line x1="776" y1="54" x2="776" y2="546" stroke="#CBD5E1" stroke-width="2.5" stroke-dasharray="7 9"/>

  <!-- Clipped destination poster illustration -->
  <g clip-path="url(#artClip)">
    <g transform="translate(794, 30)">
      {_art_svg(theme)}
    </g>
    <!-- Crisp subtle verdict badge floating at bottom of art -->
    <rect x="820" y="506" width="182" height="38" rx="19" fill="#0A1B33" fill-opacity="0.82"/>
    <text x="911" y="531" text-anchor="middle" font-family="Helvetica Neue, Arial, sans-serif" font-size="15" font-weight="800" fill="#4ADE80" letter-spacing="0.9">{verdict}</text>
  </g>
  </g>
</svg>
"""

    stem = f"deal_{origin}_{dest}_{deal.get('depart_date', 'x')}_{uuid.uuid4().hex[:6]}"
    svg_path = CARDS_DIR / f"{stem}.svg"
    png_path = CARDS_DIR / f"{stem}.svg.png"
    jpg_path = out_path or (CARDS_DIR / f"{stem}.jpg")
    svg_path.write_text(svg, encoding="utf-8")

    subprocess.run(["qlmanage", "-t", "-s", "1200", "-o", str(CARDS_DIR), str(svg_path)], check=True, capture_output=True)
    subprocess.run(["sips", "-c", "600", "1200", "-s", "format", "jpeg", "-s", "formatOptions", "92", str(png_path), "--out", str(jpg_path)], check=True, capture_output=True)
    try:
        svg_path.unlink(missing_ok=True)
        png_path.unlink(missing_ok=True)
    except OSError:
        pass
    return jpg_path


def format_deal_caption(deal: dict[str, Any]) -> str:
    dest = (deal.get("destination_iata") or deal.get("destination") or "").upper()
    meta = DEST_META.get(dest, (deal.get("city_name") or dest, deal.get("country") or "", "✈️", "Round-trip deal spotted by your fare radar.", "default"))
    city, country, flag, tagline, _ = meta
    city = deal.get("city_name") or city
    price_s = fmt_inr(deal["price"], deal.get("currency", "INR"))
    trip_word = "ROUND TRIP" if deal.get("return_date") else "ONE WAY"
    usual_s = f" (usually {fmt_inr(deal['usual_price'], deal.get('currency', 'INR'))})" if deal.get("usual_price") else ""
    origin_line = ""
    if deal.get("is_alt_airport"):
        origin_line = f"\n🔥 Alt-airport steal: depart *{deal['origin']}* instead of {deal.get('home_airport', 'BLR')} (net save ~{fmt_inr(deal.get('net_savings'), deal.get('currency', 'INR'))} after est. positioning!)"
    stops_s = "Direct" if deal.get("stops") == 0 else f"{deal.get('stops', 1)} stop"
    dates_s = f"{deal.get('depart_date')} ⇄ {deal.get('return_date')}" if deal.get("return_date") else f"{deal.get('depart_date')}"
    link = deal.get("booking_url") or ""
    lines = [
        f"{flag} {city.upper()} FOR JUST {price_s} {trip_word}!{usual_s}",
        "",
        tagline,
        f"📅 {dates_s} · {deal.get('airline') or 'Airline'} · {stops_s} · {deal.get('cabin', 'economy').title()}",
        f"🎯 Verdict: {deal.get('verdict', 'DEAL')} ({deal.get('score', '-')}/100){origin_line}",
    ]
    if link:
        lines.extend(["", f"Check out & book:\n{link}"])
    return "\n".join(lines)


def send_telegram_photo(token: str, chat_id: str, photo_path: Path, caption: str) -> dict[str, Any]:
    """Upload JPEG deal card directly to Telegram with rich caption + booking link."""
    boundary = f"----AgDeal{uuid.uuid4().hex}"
    img_bytes = photo_path.read_bytes()
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n".encode("utf-8"),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption[:1020]}\r\n".encode("utf-8"),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{photo_path.name}\"\r\nContent-Type: image/jpeg\r\n\r\n".encode("utf-8") + img_bytes + b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": exc.read().decode("utf-8", errors="replace")}
