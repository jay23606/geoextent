"""
Content providers for geoextent.

This package contains modules for extracting data from various research repositories.
"""

# Import all content providers
from . import providers
from . import Zenodo
from . import InvenioRDM
from . import Figshare
from . import Dryad
from . import Pangaea
from . import OSF
from . import Dataverse
from . import GFZ
from . import journals
from . import Opara
from . import BGR
from . import Senckenberg
from . import MendeleyData
from . import Wikidata
from . import FourTU
from . import RADAR
from . import ArcticDataCenter
from . import DataOne
from . import DEIMSSDR
from . import ELTERDAR
from . import BAW
from . import MDIDE
from . import GDIDE
from . import HALODB
from . import GEOMARMaps
from . import OSIS
from . import ERDDAP
from . import GBIF
from . import SEANOE
from . import GeoScienceWorld
from . import UKCEH
from . import CKAN
from . import NFDI4Earth
from . import STAC
from . import GitHostProvider
from . import GitHub
from . import GitLab
from . import Forgejo
from . import SoftwareHeritage
from . import RemoteRaster

__all__ = [
    "providers",
    "Zenodo",
    "InvenioRDM",
    "Figshare",
    "Dryad",
    "Pangaea",
    "OSF",
    "Dataverse",
    "GFZ",
    "journals",
    "Opara",
    "BGR",
    "Senckenberg",
    "MendeleyData",
    "Wikidata",
    "FourTU",
    "RADAR",
    "ArcticDataCenter",
    "DataOne",
    "DEIMSSDR",
    "ELTERDAR",
    "BAW",
    "MDIDE",
    "GDIDE",
    "HALODB",
    "GEOMARMaps",
    "OSIS",
    "ERDDAP",
    "GBIF",
    "SEANOE",
    "GeoScienceWorld",
    "UKCEH",
    "CKAN",
    "NFDI4Earth",
    "STAC",
    "GitHostProvider",
    "GitHub",
    "GitLab",
    "Forgejo",
    "SoftwareHeritage",
    "RemoteRaster",
]
