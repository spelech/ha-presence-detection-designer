# Changelog

## [0.8.2](https://github.com/spelech/ha-presence-detection-designer/compare/v0.8.1...v0.8.2) (2026-12-05)


### Bug Fixes

* **hmm,mcp:** invalidate HMM topology cache on config edits and fix pdd_explain_room ([#54](https://github.com/spelech/ha-presence-detection-designer/issues/54)) ([383b317](https://github.com/spelech/ha-presence-detection-designer/commit/383b31778593e628e7ff46fd4dd8a8dae1d5938d))
* **privacy:** scrub personal floorplan geometry, hardcoded entity IDs, LAN IPs, and personal identifiers ([#55](https://github.com/spelech/ha-presence-detection-designer/issues/55)) ([832b73f](https://github.com/spelech/ha-presence-detection-designer/commit/832b73f74c2a804ee42cbc1955963addc6f64ae0))
* **ui,entities:** add HMM/Private BLE card fallbacks and house mode switch/select entities ([#52](https://github.com/spelech/ha-presence-detection-designer/issues/52)) ([c3d5779](https://github.com/spelech/ha-presence-detection-designer/commit/c3d57791b2c80a8f38bc84cfa0b9b32b167cb6f1))

## [0.8.1](https://github.com/spelech/ha-presence-detection-designer/compare/v0.8.0...v0.8.1) (2026-12-05)


### Bug Fixes

* **release:** attach HACS zip in release-please and sync MCP server version ([#49](https://github.com/spelech/ha-presence-detection-designer/issues/49)) ([ef64523](https://github.com/spelech/ha-presence-detection-designer/commit/ef64523cb27e9bd4a7850a7727f718f8ed757cc8))
* **spatial,mcp:** strip keypad PIRs, preserve curated room configs, and fix configure_room ([#51](https://github.com/spelech/ha-presence-detection-designer/issues/51)) ([99f6d85](https://github.com/spelech/ha-presence-detection-designer/commit/99f6d856e02cacbf13bb9984449e4d5fea9b3141))

## [0.8.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.7.4...v0.8.0) (2026-12-04)


### Features

* **hmm:** formal HMM-01..06 requirements, normalized thresholds, topology spillover, fast self-correction & Tier-2 edge vision ([#46](https://github.com/spelech/ha-presence-detection-designer/issues/46)) ([2784cfa](https://github.com/spelech/ha-presence-detection-designer/commit/2784cfa2bd4943e6d3bc247de93af5c2318e3619))
* **mcp:** add shared PDD service layer, Streamable HTTP MCP endpoint, REST diagnostics parity, and usage telemetry (MCP-01..04) ([#45](https://github.com/spelech/ha-presence-detection-designer/issues/45)) ([a4b5c86](https://github.com/spelech/ha-presence-detection-designer/commit/a4b5c86fdda18ba3e1910d982cf83250bea42be7))
* **person:** single-owner ResidentPresenceResolver and EKF/HMM bounded liveness (PERSON-01..03, GUARD-01) ([#44](https://github.com/spelech/ha-presence-detection-designer/issues/44)) ([c506524](https://github.com/spelech/ha-presence-detection-designer/commit/c506524d1bc124fa2181e0b885fcd6fb27a468b7))
