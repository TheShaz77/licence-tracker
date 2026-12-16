from .boc import BoCSource
from .acceptance_affiliates import AcceptanceAffiliatesSource
from .austrac_vasp import AUSTRACRemittanceSource, AUSTRACVASPSource
from .brazil import BrazilSource
from .cfd_us_uae import UAEOnshoreCFDSource, UAEProfileCFDSource, USRetailForexSource
from .cfd_web import ASICCFDSource, CFDWebSource
from .eba import EBASource
from .ecb import ECBSource
from .fca import FCACFDSource, FCASource
from .finma import FINMASource
from .fincen import FinCENSource
from .fintrac import FINTRACSource
from .mica import MiCASource
from .opensanctions_msb import OpenSanctionsMSBSource
from .southafrica import ZA_SOURCES
from .swiss_sro import CHSROListsSource, CHSROSource
from .za_wiki import ZABanksWikiSource
from .pra import PRASource

ALL_SOURCES = {s.name: s for s in (FCASource(), FCACFDSource(), PRASource(), EBASource(), ECBSource(), FINMASource(),
                                     FINTRACSource(), BoCSource(), FinCENSource(), OpenSanctionsMSBSource(), MiCASource(), CHSROSource(), CHSROListsSource(), ZABanksWikiSource(),
                                     AUSTRACVASPSource(), AUSTRACRemittanceSource(), AcceptanceAffiliatesSource(),
                                     USRetailForexSource(), CFDWebSource(), ASICCFDSource(), UAEOnshoreCFDSource(), UAEProfileCFDSource("DFSA"),
                                     UAEProfileCFDSource("FSRA"), *ZA_SOURCES, BrazilSource())}
