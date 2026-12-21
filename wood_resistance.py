"""Houtvochtgehalte (MC) uit elektrische weerstand, per houtsoort.

Weerstandsmethode (xylohygrometer): MC = (log10(log10(R) + 1) - A) / B, met R in MΩ.
Coëfficiënten per soort uit de kalibratie (Formulas calculo.pdf). Temperatuur-onafhankelijk:
de kalibratie geldt op één referentietemperatuur, dus geen temp-correctie in deze formule.

Let op: dit is het *gemeten* actuele vochtgehalte van het hout, niet de EMC uit wood.py
(dat is het berekende evenwichtsvocht uit luchttemp/RV, waar het hout naartoe gaat).
"""
import math

# soort -> (A, B); B is negatief. Geldig gebied ~9-25 % MC (onder vezelverzadiging).
SPECIES = {
    'iroko': (1.33626, -0.07511565),
    'chestnut': (1.03248, -0.041097),
}


def moisture_from_resistance(resistance_ohm, species):
    """MC in % uit weerstand in ohm. None bij ongeldige/buiten-bereik meting.

    Het multimeter-script levert ohm; de formule wil MΩ (R / 1e6).
    """
    coeffs = SPECIES.get(species)
    if coeffs is None:
        raise ValueError(f'onbekende houtsoort: {species!r}')
    if resistance_ohm is None or resistance_ohm <= 0:
        return None
    a, b = coeffs
    r_mohm = resistance_ohm / 1e6
    inner = math.log10(r_mohm) + 1          # kan <= 0 bij zeer nat hout (> ~30 %, methode ongeldig)
    if inner <= 0:
        return None
    return (math.log10(inner) - a) / b


if __name__ == '__main__':
    # IJkpunten uit Formulas calculo.pdf (MΩ -> verwacht MC %). Oracle = hun eigen tabel.
    cases = [
        ('iroko', 10.0, 13.78),
        ('iroko', 2.305, 16.0),
        ('iroko', 0.194, 25.0),
        ('iroko', 702.804, 10.0),
        ('chestnut', 23.495, 16.0),
        ('chestnut', 1.027, 25.0),
        ('chestnut', 3966.456, 9.0),
    ]
    for species, r_mohm, expected in cases:
        got = moisture_from_resistance(r_mohm * 1e6, species)
        assert abs(got - expected) < 0.02, f'{species} {r_mohm} MΩ: {got:.3f} != {expected}'
    assert moisture_from_resistance(0, 'iroko') is None
    assert moisture_from_resistance(-5, 'iroko') is None
    assert moisture_from_resistance(1, 'iroko') is None        # 1 ohm = 1e-6 MΩ, te nat -> None
    print('ok')
