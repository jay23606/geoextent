# Data Sources

| Data Source         | Dataset name                      | Format    | License                            |
|---------------------|-----------------------------------|-----------|------------------------------------|
| [sf]                | nc                                | gpkg      | COPYRIGHT HOLDER: Edzer Pebesma    |
| [sf]                | overpass                          | osm       | ODbL                               |
| [INSPIRE]           | clc_1000_PT                       | gml       |                                    |
| [Geosoftware2]      | wf_100m_klas                      | geotif    | MIT                                |
| [zenodo](https://doi.org/10.5072/zenodo.256820)            | cities_NL                         | csv       | CC-BY                              |
| [zenodo](https://doi.org/10.5281/zenodo.3926884)          | 3D CMT catalog in the Kanto region, Japan                     | csv       | CC-BY 4                            |
| [Geosoftware2]      | muenster_ring_zeit                | geojson   | MIT                                |
| [unidata]           | ECMWF_ERA-40_subset1              | netcdf    |                                    |
| [geojson.io]        | aasee                             | kml       |                                    |
| [govdata]           | Abgrabungen_Kreis_Kleve_Shape     | shp       | free license                       |
| [Geosoftware2]      | wf_100m_klas                      | geotif    | MIT                                |
| [geoextent]         | onePoint                          | geojson   | PDDL                               |
| [geoextent]         | invalid_coordinate                | geojson   | PDDL                               |
| [Carto BCN / martgnz]         | Barcelona districts                          | geojson   | CC-BY 4.0                              |
| [Google]         | abstractviews_timeprimitive_example                         | kml   | CC-BY 4.0                              |
| [Tkrajina]        | gpx1.1_with_all_fields.gpx                         | gpx   | Apache License 2.0                             |
| [geoextent]        | ifgi_to_denkpause.shp                        | shp   | PDDL    |
| [geoextent]        | wandelroute_maastricht.gpkg                        | gpkg   | PDDL    |
| [geoextent]        | zeroes.nc                        | netcdf   | PDDL    |
| [Copernicus]        | MSK_SNWPRB_60m                        | jp2   | [Copernicus Sentinel Data]    |
| [Zenodo](https://zenodo.org/record/4323616)        | Churfirsten_30m                      | asc  | CC-BY 4.0    |
| [FlatGeobuf](https://github.com/flatgeobuf/flatgeobuf/blob/master/test/data/countries.fgb) | countries | fgb | BSD-2-Clause |
| [EMSO ERDDAP](https://erddap.emso.eu/erddap/tabledap/allDatasets.html) | allDatasets_emso (4 rows of the dataset listing) | csv | |
| [Ifremer ERDDAP](https://erddap.ifremer.fr/erddap/tabledap/allDatasets.html) | allDatasets_ifremer (8 rows of the dataset listing) | csv | |
| [DataCite REST API](https://api.datacite.org/dois/10.5880/fidgeo.2025.110) | datacite/dois_10.5880 (answers for 14 DOIs, 2026-12-23, shortened to `doi`, `url`, `titles`, `dates` and `geoLocations`; some without `titles`) | json | CC0 1.0 |
| [geoextent] | pdf/field_report (made with `tests/_pdf_helpers.py`) | pdf | PDDL |
| [Müller et al. 2024, SOIL 10, 349-365](https://doi.org/10.5194/soil-10-349-2024) | pdf/grobid_soil-10-349-2024.tei (answer of GROBID 0.9.1 for the article's PDF, 2026-12-23, shortened: two authors without e-mail addresses, three sections, one figure, one table, one reference) | xml | CC BY 4.0 |

[sf]: https://github.com/r-spatial/sf
[geoextent]: https://github.com/nuest/geoextent
[Geosoftware2]: https://github.com/carobro/Geosoftware2
[INSPIRE]:      https://themes.jrc.ec.europa.eu/file/view/107486/example-of-gml-file-conformant-to-inspire-land-cover-vector-application-schema
[unidata]: https://www.unidata.ucar.edu/software/netcdf/examples/files.html
[geojson.io]: http://geojson.io
[govdata]: https://offenedaten.kreis-kleve.de/files/?dir=Fachbereich_6/gisverb/Abgrabungen_Kreis_Kleve
[Carto BCN / martgnz]: https://github.com/martgnz/bcn-geodata/tree/master/districtes
[Google]: https://developers.google.com/kml/documentation/time#gps
[Tkrajina]: https://github.com/tkrajina/gpxpy/blob/dev/test_files/gpx1.1_with_all_fields.gpx
[Copernicus]: https://scihub.copernicus.eu/dhus/odata/v1/Products('e6b0b515-cc16-4e70-94ba-12e80db73d19')/$value
[Copernicus Sentinel Data]: https://sentinel.esa.int/documents/247904/690755/Sentinel_Data_Legal_Notice
