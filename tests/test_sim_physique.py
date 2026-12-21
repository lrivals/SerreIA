"""Modèle physique du simulateur (docs/18 S3) : psychrométrie, chaleur latente de la
brumisation, échanges de la ventilation, cuve (évaporation, flotteur), retards des
actionneurs, et choix du modèle (`--modele`, `modele_physique:`)."""

import math
from datetime import UTC, datetime, timedelta

import pytest

from common.mqtt import Actuator
from edge.controller import psychro
from edge.publisher import LoopbackBus, LoopbackPublisher
from sim.model import (
    CHALEUR_LATENTE_J_G,
    ZoneModel,
    ZoneModelPhysique,
    ZoneParams,
    hr_de,
    humidite_absolue,
    p_sat,
    point_rosee,
    vpd,
)
from sim.scenario import Scenario
from sim.simulation import Simulation
from sim.weather import WeatherState

T0 = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
# serre isolée de ses échanges lents : seuls jouent les effets testés
ISOLEE = dict(
    tau_s=1e12,
    tau_hr_s=1e12,
    transpiration_g_m3_h_kpa=0.0,
    hausse_soleil=0.0,
    surface_paroi_m2_m3=0.0,
)

SANS_CIEL = dict(echange_paroi_ciel=0.0)  # nuit sans refroidissement par rayonnement


def meteo(t_ext=20.0, hr_ext=60.0, rayonnement=0.0, nuages=0.0) -> WeatherState:
    return WeatherState(t_ext, rayonnement, hr_ext, 1013.0, nuages)


def jumeaux(n=2, **params) -> list[ZoneModelPhysique]:
    """Zones identiques (même graine : même bruit), pour isoler l'effet d'un actionneur."""
    return [ZoneModelPhysique("z1", ZoneParams(**params), seed=3) for _ in range(n)]


def avancer(m, secondes, act=None, w=None, dt=10.0, t=T0):
    for _ in range(int(secondes / dt)):
        t += timedelta(seconds=dt)
        m.step(t, dt, w or meteo(), act or {})
    return m


# --- psychrométrie -----------------------------------------------------------------------


def test_magnus_tetens_valeurs_de_reference():
    assert p_sat(0.0) == pytest.approx(0.6108, abs=1e-4)
    assert p_sat(20.0) == pytest.approx(2.338, abs=0.01)
    assert p_sat(100.0) == pytest.approx(101.3, rel=0.02)
    assert vpd(25.0, 90.0) == pytest.approx(0.317, abs=0.002)  # table de Shamshiri 2018
    assert humidite_absolue(20.0, 100.0) == pytest.approx(17.3, abs=0.1)  # g/m³
    assert humidite_absolue(30.0, 50.0) == pytest.approx(15.2, abs=0.1)


@pytest.mark.parametrize("t,hr", [(5.0, 95.0), (18.0, 70.0), (25.0, 40.0), (35.0, 60.0)])
def test_psychrometrie_coherente_avec_le_controleur(t, hr):
    """Même formule (Tetens) que le contrôleur, écrite séparément : le simulateur est la
    vérité, une erreur d'un côté se verrait."""
    assert vpd(t, hr) == pytest.approx(psychro.vpd(t, hr), rel=1e-9)
    assert humidite_absolue(t, hr) == pytest.approx(psychro.humidite_absolue(t, hr), rel=1e-9)
    assert hr_de(t, humidite_absolue(t, hr)) == pytest.approx(hr, rel=1e-9)


def test_hr_recalculee_a_humidite_absolue_constante():
    m = ZoneModelPhysique("z1")
    m.t, m.hr = 15.0, 80.0
    ha = m.ha
    m.t = 25.0  # chauffée, sans eau ajoutée ni retirée
    assert m.ha == ha and m.humidite_absolue == pytest.approx(ha)
    assert m.hr == pytest.approx(80.0 * p_sat(15.0) / p_sat(25.0) * 298.15 / 288.15, rel=1e-6)
    assert m.hr < 50 and m.vpd > 1.5
    m.t = 5.0  # refroidie sous le point de rosée : HR bornée à 100 %
    assert m.hr == 100.0 and m.vpd == 0.0


def test_chauffage_baisse_hr_et_monte_vpd():
    p = dict(tau_hr_s=1e12, transpiration_g_m3_h_kpa=0.0, inertie_chauffage_s=0.0, **SANS_CIEL)
    m = ZoneModelPhysique("z1", ZoneParams(**p))
    m.t, m.hr = 15.0, 85.0
    ha, vpd0 = m.ha, m.vpd
    avancer(m, 1800, {Actuator.CHAUFFAGE: 1.0}, meteo(t_ext=15.0))
    assert m.t > 20.0
    assert m.ha == pytest.approx(ha, abs=0.05)  # l'eau de l'air ne change pas (bruit près)
    assert m.hr < 65.0 and m.vpd > vpd0 + 0.5


def test_vpd_expose_aussi_par_le_modele_simple():
    m = ZoneModel("z1")
    m.t, m.hr = 25.0, 90.0
    assert m.vpd == pytest.approx(0.317, abs=0.002)
    assert m.humidite_absolue == pytest.approx(humidite_absolue(25.0, 90.0))


# --- brumisation et condensation (chaleur latente) ---------------------------------------


def test_brumisation_refroidit_et_humidifie():
    brume, temoin = jumeaux(**ISOLEE)
    for m in (brume, temoin):
        m.t, m.hr = 32.0, 35.0
    t = T0 + timedelta(seconds=10)
    brume.step(t, 10, meteo(t_ext=32.0, hr_ext=35.0), {Actuator.BRUMISATEUR: 1.0})
    temoin.step(t, 10, meteo(t_ext=32.0, hr_ext=35.0), {})
    eau = ZoneParams().brumisation_g_m3_s * 10
    assert brume.brume_g_m3 == pytest.approx(eau)  # air sec : tout s'évapore
    assert brume.ha - temoin.ha == pytest.approx(eau)
    refroidissement = CHALEUR_LATENTE_J_G * eau / ZoneParams().capacite_thermique_j_m3_k
    assert temoin.t - brume.t == pytest.approx(refroidissement)
    assert brume.hr > temoin.hr

    avancer(brume, 600, {Actuator.BRUMISATEUR: 1.0}, meteo(t_ext=32.0, hr_ext=35.0))
    avancer(temoin, 600, {}, meteo(t_ext=32.0, hr_ext=35.0))
    assert temoin.t - brume.t > 3.0  # ~4 °C en 10 min de brumisation dans l'air sec
    assert brume.hr > temoin.hr + 20.0


def test_brumisation_sans_effet_dans_un_air_sature():
    brume, temoin = jumeaux(**ISOLEE)
    for m in (brume, temoin):
        m.t, m.hr = 20.0, 100.0
    avancer(brume, 10, {Actuator.BRUMISATEUR: 1.0}, meteo(t_ext=20.0, hr_ext=100.0))
    avancer(temoin, 10, {}, meteo(t_ext=20.0, hr_ext=100.0))
    assert brume.brume_g_m3 == 0.0  # l'eau pulvérisée retombe sans s'évaporer
    assert brume.t == pytest.approx(temoin.t) and brume.ha == pytest.approx(temoin.ha)


def test_condensation_rend_la_chaleur_latente():
    m = ZoneModelPhysique("z1", ZoneParams(**ISOLEE))
    m.t = 15.0
    sat = humidite_absolue(15.0, 100.0)
    m.ha = sat + 1.0  # sursaturé : 1 g/m³ en trop
    avancer(m, 10, w=meteo(t_ext=15.0, hr_ext=100.0))
    # l'air réchauffé par la condensation tient plus d'eau : x = 1 − 0,82 × 0,68 x ≈ 0,64
    assert m.condensation_g_m3 == pytest.approx(0.64, abs=0.05)
    assert m.t > 15.0 + 0.3  # +0.68 °C par g/m³ condensé
    assert m.hr == pytest.approx(100.0)


# --- ventilation et transpiration --------------------------------------------------------


def test_ventilation_echange_humidite_absolue_avec_exterieur():
    venti, temoin = jumeaux(**ISOLEE, retard_ventilo_s=0.0)
    for m in (venti, temoin):
        m.t, m.hr = 25.0, 90.0
    dehors = meteo(t_ext=25.0, hr_ext=40.0)
    ha_ext = humidite_absolue(25.0, 40.0)
    avancer(venti, 900, {Actuator.VENTILO: 1.0}, dehors)
    avancer(temoin, 900, {}, dehors)
    assert temoin.ha == pytest.approx(humidite_absolue(25.0, 90.0), abs=0.1)
    # 900 s pour une constante de 300 s : il reste e⁻³ ≈ 5 % de l'écart
    ecart0 = humidite_absolue(25.0, 90.0) - ha_ext
    assert venti.ha - ha_ext == pytest.approx(ecart0 * math.exp(-3), abs=0.3)
    assert venti.hr < 45.0

    # air extérieur froid et humide : la ventilation le fait entrer, l'HR dépend de la T°
    froid = ZoneModelPhysique("z1", ZoneParams(**ISOLEE, retard_ventilo_s=0.0))
    froid.t, froid.hr = 25.0, 50.0
    avancer(froid, 3600, {Actuator.VENTILO: 1.0}, meteo(t_ext=5.0, hr_ext=90.0))
    assert froid.ha == pytest.approx(humidite_absolue(5.0, 90.0), abs=0.3)


def test_transpiration_suit_vpd_et_lumiere():
    p = dict(ISOLEE, transpiration_g_m3_h_kpa=10.0)
    jour, nuit = jumeaux(**p)
    for m in (jour, nuit):
        m.t, m.hr = 28.0, 50.0
    ha0 = jour.ha
    avancer(jour, 600, w=meteo(t_ext=28.0, rayonnement=800.0))
    avancer(nuit, 600, w=meteo(t_ext=28.0, rayonnement=0.0))
    assert jour.ha - ha0 > 3 * (nuit.ha - ha0) > 0
    humide = ZoneModelPhysique("z1", ZoneParams(**p))
    humide.t, humide.hr = 28.0, 98.0
    ha_h = humide.ha
    avancer(humide, 600, w=meteo(t_ext=28.0, rayonnement=800.0))
    assert humide.ha - ha_h < (jour.ha - ha0) / 5  # VPD faible : les plantes transpirent peu


# --- retards des actionneurs -------------------------------------------------------------


def test_ventilateur_effectif_apres_10_s():
    m = ZoneModelPhysique("z1")
    on = {Actuator.VENTILO: 1.0}
    avancer(m, 5, on, dt=1.0)
    assert m.ventilo == pytest.approx(0.5)
    avancer(m, 5, on, dt=1.0)
    assert m.ventilo == pytest.approx(1.0)
    avancer(m, 3, {}, dt=1.0)
    assert m.ventilo == pytest.approx(0.7)  # et ralentit en 10 s aussi

    pas = ZoneModelPhysique("z1")  # pas de 10 s : moitié de l'effet au premier pas
    assert pas._actionneurs(on, 10.0) == (pytest.approx(0.5), 0.0) and pas.ventilo == 1.0
    assert pas._actionneurs(on, 10.0) == (1.0, 0.0)
    assert ZoneModel("z1")._actionneurs(on, 10.0) == (1.0, 0.0)  # simple : sans retard


def test_ventilateur_retarde_le_refroidissement():
    lent, immediat, temoin = jumeaux(3, **ISOLEE)
    immediat.p = ZoneParams(**ISOLEE, retard_ventilo_s=0.0)
    for m in (lent, immediat, temoin):
        m.t = 35.0
    avancer(lent, 10, {Actuator.VENTILO: 1.0}, meteo(t_ext=20.0))
    avancer(immediat, 10, {Actuator.VENTILO: 1.0}, meteo(t_ext=20.0))
    avancer(temoin, 10, {}, meteo(t_ext=20.0))
    assert temoin.t - immediat.t == pytest.approx(15.0 * 10 / 300)  # 0.5 °C au premier pas
    assert temoin.t - lent.t == pytest.approx((temoin.t - immediat.t) / 2)


def test_chauffage_a_inertie():
    p = dict(tau_hr_s=1e12, transpiration_g_m3_h_kpa=0.0)
    m, immediat = jumeaux(**p)
    immediat.p = ZoneParams(**p, inertie_chauffage_s=0.0)
    avancer(m, 300, {Actuator.CHAUFFAGE: 1.0})
    avancer(immediat, 300, {Actuator.CHAUFFAGE: 1.0})
    assert m.chauffage == pytest.approx(1 - math.exp(-1), rel=1e-6)  # τ = 300 s
    assert m.t < immediat.t - 0.3  # monte moins vite
    arret, arret_immediat = m.t, immediat.t
    avancer(m, 120, {})  # coupé : la résistance chaude chauffe encore
    avancer(immediat, 120, {})
    assert m.chauffage == pytest.approx((1 - math.exp(-1)) * math.exp(-0.4), rel=1e-6)
    assert (m.t - arret) - (immediat.t - arret_immediat) > 0.2


# --- parois et LED (docs/22 L13) ----------------------------------------------------------

SEC = dict(transpiration_g_m3_h_kpa=0.0, surface_paroi_m2_m3=0.0)  # bilan de chaleur seul


def test_led_chauffe_selon_le_bilan_de_puissance():
    """Serre fermée, nuit, LED à 100 % : hausse = P × (1 − η) / (U × A), à 5 % près."""
    p = dict(**SEC, **SANS_CIEL, puissance_led_w=1200.0, led_umol_j=2.5, deperdition_w_k=100.0)
    led, temoin = jumeaux(**p)
    for m in (led, temoin):
        m.t = m.t_paroi = 10.0
    dehors = meteo(t_ext=10.0)
    avancer(led, 1800, {Actuator.LED: 1.0}, dehors)
    avancer(temoin, 1800, {}, dehors)
    attendu = 1200.0 * (1 - 2.5 / 4.57) / 100.0
    assert led.chaleur_led == pytest.approx(1 - math.exp(-1))  # le luminaire chauffe en 30 min
    assert led.t - temoin.t < 0.5 * attendu
    avancer(led, 6 * 3600, {Actuator.LED: 1.0}, dehors)
    avancer(temoin, 6 * 3600, {}, dehors)
    assert led.t - temoin.t == pytest.approx(attendu, rel=0.05)
    assert led.t - 10.0 == pytest.approx(attendu, rel=0.1)  # bruit de T° compris
    assert led.lux > 0 and led.hausse_led == pytest.approx(attendu)


def test_modele_simple_ignore_la_chaleur_des_led():
    a, b = (ZoneModel("z1", seed=1) for _ in range(2))
    avancer(a, 3600, {Actuator.LED: 1.0})
    avancer(b, 3600, {})
    assert a.t == b.t  # attendus des scénarios inchangés


def test_paroi_ne_change_pas_la_perte_totale():
    """Sans ciel ni condensation, air-paroi-extérieur en série donne la constante `tau_s`."""
    p = dict(**SEC, **SANS_CIEL)
    m, sans_inertie = jumeaux(**p)
    sans_inertie.p = ZoneParams(**p, inertie_paroi_s=0.0)
    for x in (m, sans_inertie):
        x.t = x.t_paroi = 30.0
        avancer(x, 1800, w=meteo(t_ext=10.0))
    assert sans_inertie.t == pytest.approx(10 + 20 * math.exp(-1), abs=0.3)
    assert sans_inertie.t < m.t < sans_inertie.t + 2.0  # la paroi chaude retarde un peu la perte
    part = 15.0 / 18.5  # la paroi, côté froid, prend presque tout l'écart
    ecart = sans_inertie.t - sans_inertie.t_paroi
    assert ecart == pytest.approx(part * (sans_inertie.t - 10.0), abs=0.1)


def test_nuit_claire_refroidit_la_paroi_sous_l_exterieur():
    claire, couverte = jumeaux(**SEC)
    for m, nuages in ((claire, 0.0), (couverte, 1.0)):
        m.t = m.t_paroi = 5.0
        avancer(m, 6 * 3600, w=meteo(t_ext=5.0, nuages=nuages))
    assert 5.0 - 3.5 < claire.t_paroi < 5.0 - 2.0  # inversion thermique des tunnels non chauffés
    assert claire.t_paroi < couverte.t_paroi < 5.0
    jour = ZoneModelPhysique("z1", ZoneParams(**SEC, hausse_soleil=0.0))
    jour.t = jour.t_paroi = 5.0
    avancer(jour, 6 * 3600, w=meteo(t_ext=5.0, rayonnement=200.0))
    assert jour.t_paroi == pytest.approx(5.0, abs=0.4)  # effet compté la nuit seulement


def test_paroi_froide_condense_et_asseche_l_air():
    """L'air n'est pas saturé, mais la paroi est sous son point de rosée."""
    p = dict(tau_hr_s=1e12, transpiration_g_m3_h_kpa=0.0, tau_s=1e12)
    m = ZoneModelPhysique("z1", ZoneParams(**p))
    m.t, m.hr, m.t_paroi = 18.0, 85.0, 8.0
    seche = ZoneModelPhysique("z1", ZoneParams(**p, surface_paroi_m2_m3=0.0))
    seche.t, seche.hr, seche.t_paroi = 18.0, 85.0, 8.0
    assert m.ecart_rosee_paroi < -5.0 and m.hr < 100.0
    ha0 = m.ha
    for x in (m, seche):
        avancer(x, 3600, w=meteo(t_ext=5.0))
    assert m.condensation_paroi > 2.0 and seche.condensation_paroi == 0.0
    assert m.ha == pytest.approx(ha0 - m.condensation_paroi, abs=0.1)  # l'eau est conservée
    # l'air tend vers l'humidité saturante de la paroi, sans passer dessous
    assert m.ha == pytest.approx(humidite_absolue(m.t_paroi, 100.0), abs=0.2)
    assert m.ecart_rosee_paroi == pytest.approx(0.0, abs=0.4)
    assert m.hr < seche.hr - 20.0


def test_condensation_rechauffe_la_paroi():
    humide, seche = jumeaux(tau_hr_s=1e12, transpiration_g_m3_h_kpa=0.0, tau_s=1e12)
    seche.p = ZoneParams(**ISOLEE)
    for m in (humide, seche):
        m.t, m.hr, m.t_paroi = 25.0, 95.0, 5.0
        avancer(m, 120, w=meteo(t_ext=5.0))
    assert humide.t_paroi > seche.t_paroi + 0.5


def test_le_pas_de_temps_ne_change_pas_la_nuit():
    """Même nuit humide au pas de 10 s et de 60 s : pas d'oscillation de la paroi."""
    fins = []
    for dt in (10.0, 60.0):
        m = ZoneModelPhysique("z1", seed=1)
        m.t, m.hr = 20.0, 90.0
        fins.append(avancer(m, 8 * 3600, w=meteo(t_ext=6.0, hr_ext=85.0), dt=dt))
    a, b = fins
    assert a.t == pytest.approx(b.t, abs=0.6) and a.hr == pytest.approx(b.hr, abs=3.0)
    assert a.condensation_paroi == pytest.approx(b.condensation_paroi, rel=0.1)


@pytest.mark.parametrize("t,hr", [(5.0, 95.0), (18.0, 70.0), (30.0, 40.0)])
def test_point_de_rosee_comme_le_controleur(t, hr):
    ha = humidite_absolue(t, hr)
    assert point_rosee(humidite_absolue(t, 100.0)) == pytest.approx(t, abs=1e-6)
    # le contrôleur part de la pression de vapeur, le simulateur de l'humidité absolue
    assert point_rosee(ha) == pytest.approx(psychro.point_de_rosee(t, hr), abs=1.0)


# --- cuve : évaporation et appoint -------------------------------------------------------


def test_cuve_baisse_par_evaporation_et_concentre_ec():
    p = dict(hydro=True, niveau_conso_jour=0.0, ec_conso_jour=0.0, ph_derive_jour=0.0, **SANS_CIEL)
    sec = ZoneModelPhysique("z2", ZoneParams(**p))
    sec.t, sec.hr, sec.t_eau = 25.0, 30.0, 25.0
    avancer(sec, 86400, w=meteo(t_ext=25.0, hr_ext=30.0), dt=60.0)
    ecart = p_sat(25.0) * 0.7  # kPa, eau et air à 25 °C, air à ~30 %
    attendu = ZoneParams().evaporation_cuve_pct_jour_kpa * ecart
    assert sec.evaporation_cuve == pytest.approx(attendu, rel=0.1)
    assert sec.niveau == pytest.approx(80.0 - sec.evaporation_cuve)
    assert sec.ec == pytest.approx(1.3 * 80.0 / sec.niveau, rel=1e-6)  # les sels restent

    sature = ZoneModelPhysique("z2", ZoneParams(**p))
    sature.t, sature.hr, sature.t_eau = 20.0, 100.0, 20.0
    avancer(sature, 3600, w=meteo(t_ext=20.0, hr_ext=100.0), dt=60.0)
    assert sature.evaporation_cuve < 0.01


def test_flotteur_remplit_la_cuve_et_dilue():
    p = ZoneParams(hydro=True, appoint_flotteur_bas=30.0, appoint_flotteur_haut=80.0)
    m = ZoneModelPhysique("z2", p)
    m.niveau, m.ec = 29.0, 2.0
    avancer(m, 60, dt=10.0)
    assert m.appoint_ouvert and m.niveau == pytest.approx(31.0, abs=0.05)  # 2 %/min
    avancer(m, 3600, dt=10.0)
    assert not m.appoint_ouvert and 80.0 <= m.niveau < 80.5
    assert m.appoint_cuve == pytest.approx(m.niveau - 29.0 + m.evaporation_cuve, abs=0.1)
    assert m.ec < 2.0 * 30.0 / 80.0  # eau claire : l'EC suit l'inverse du volume
    niveau = m.niveau
    avancer(m, 3600, dt=10.0)
    assert m.niveau < niveau  # refermé jusqu'au prochain passage sous 30 %

    sans = ZoneModelPhysique("z2", ZoneParams(hydro=True))  # appoint manuel (forçage)
    sans.niveau = 10.0
    avancer(sans, 3600)
    assert sans.niveau < 10.0 and sans.appoint_cuve == 0.0


# --- choix du modèle ----------------------------------------------------------------------


def _scenario(**extra) -> Scenario:
    return Scenario.parse({"nom": "t", "debut": "2026-07-15T12:00+00:00", "duree_h": 1, **extra})


def test_modele_simple_par_defaut_physique_sur_demande():
    pub = LoopbackPublisher("sim", LoopbackBus())
    assert Simulation(pub, T0).modele == "simple"
    assert type(Simulation(pub, T0).models["z1"]) is ZoneModel
    sim = Simulation(pub, T0, modele="physique")
    assert all(type(m) is ZoneModelPhysique for m in sim.models.values())
    assert Simulation(pub, T0, scenario=_scenario()).modele == "simple"
    physique = _scenario(modele_physique=True)
    assert physique.modele_physique
    assert Simulation(pub, T0, scenario=physique).modele == "physique"
    assert Simulation(pub, T0, scenario=physique, modele="simple").modele == "simple"
    with pytest.raises(ValueError, match="inconnu"):
        Simulation(pub, T0, modele="cfd")


def test_parametres_physiques_reglables_par_le_scenario():
    sc = _scenario(modele_physique=True, modele={"z2": {"appoint_flotteur_bas": 40}})
    sim = Simulation(LoopbackPublisher("sim", LoopbackBus()), T0, scenario=sc)
    assert sim.models["z2"].p.appoint_flotteur_bas == 40
    for _ in range(30):
        sim.step()
    m = sim.models["z1"]
    assert 0 < m.hr <= 100 and m.vpd >= 0 and math.isfinite(m.t)
