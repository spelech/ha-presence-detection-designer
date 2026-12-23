# Changelog

## [0.15.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.14.4...v0.15.0) (2026-12-23)


### Features

* **hmm:** gate sleep-role behavior behind Sleep Mode switch and schedule ([#80](https://github.com/spelech/ha-presence-detection-designer/issues/80)) ([12907e6](https://github.com/spelech/ha-presence-detection-designer/commit/12907e6ef70bc100638ae797807b2d5160765394))

## [0.14.4](https://github.com/spelech/ha-presence-detection-designer/compare/v0.14.3...v0.14.4) (2026-12-22)


### Bug Fixes

* **mode:** stop silent lighting-mode auto-reset, topology mode overwrites, and orphaned group selects ([#78](https://github.com/spelech/ha-presence-detection-designer/issues/78)) ([541ca1f](https://github.com/spelech/ha-presence-detection-designer/commit/541ca1f75c2468044a459af90d9ae886afd89d62))

## [0.14.3](https://github.com/spelech/ha-presence-detection-designer/compare/v0.14.2...v0.14.3) (2026-12-21)


### Bug Fixes

* **hmm:** reduce Frigate dropout flapping, confirm multi-PIR rooms, and fix HA warnings ([#76](https://github.com/spelech/ha-presence-detection-designer/issues/76)) ([e09c24e](https://github.com/spelech/ha-presence-detection-designer/commit/e09c24eaeff5aa8e56f768df09546bb9db400f75))

## [0.14.2](https://github.com/spelech/ha-presence-detection-designer/compare/v0.14.1...v0.14.2) (2026-12-19)


### Bug Fixes

* discover HA area actuators and correlate manual_off_suppressed reset with spatial exit ([#74](https://github.com/spelech/ha-presence-detection-designer/issues/74)) ([da375d1](https://github.com/spelech/ha-presence-detection-designer/commit/da375d189b4ac8c19aa8e1f91aa9a4c5fd824fec))

## [0.14.1](https://github.com/spelech/ha-presence-detection-designer/compare/v0.14.0...v0.14.1) (2026-12-18)


### Bug Fixes

* align HMM-04/06/08 PIR entry, walkby escape hatches, and multi-occupant drain ([#72](https://github.com/spelech/ha-presence-detection-designer/issues/72)) ([8db8da3](https://github.com/spelech/ha-presence-detection-designer/commit/8db8da3410d97390ee7089807a089dfb332c4570))

## [0.14.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.13.0...v0.14.0) (2026-12-14)


### Features

* **lighting_mode:** add set_lighting_mode service with sticky scheduling ([#70](https://github.com/spelech/ha-presence-detection-designer/issues/70)) ([e3a3d17](https://github.com/spelech/ha-presence-detection-designer/commit/e3a3d1740a88d628b54fe0db31a5c74147de778b))

## [0.13.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.12.1...v0.13.0) (2026-12-13)


### Features

* **lighting_mode:** scope-aware vacancy auto-reset for room vs house/floor/exterior modes ([#68](https://github.com/spelech/ha-presence-detection-designer/issues/68)) ([79dad48](https://github.com/spelech/ha-presence-detection-designer/commit/79dad488470dfb78ea989db86de6921053d02a89))

## [0.12.1](https://github.com/spelech/ha-presence-detection-designer/compare/v0.12.0...v0.12.1) (2026-12-13)


### Bug Fixes

* **select:** read floorplan via store.get_floorplan() for floor lighting selectors ([#66](https://github.com/spelech/ha-presence-detection-designer/issues/66)) ([25b97c7](https://github.com/spelech/ha-presence-detection-designer/commit/25b97c7c9fa2436ba169d5bdfe9927491de9bc84))

## [0.12.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.11.0...v0.12.0) (2026-12-13)


### Features

* add house, floor, and exterior lighting mode selectors ([#64](https://github.com/spelech/ha-presence-detection-designer/issues/64)) ([0e6c478](https://github.com/spelech/ha-presence-detection-designer/commit/0e6c4785d1b544520d1e9977add107854ede2404))

## [0.11.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.10.0...v0.11.0) (2026-12-13)


### Features

* add per-room Lighting Mode select entity with vacancy auto-reset ([#62](https://github.com/spelech/ha-presence-detection-designer/issues/62)) ([fe7e00f](https://github.com/spelech/ha-presence-detection-designer/commit/fe7e00ffdcc5929a37f38f794d20fc23ea44c626))

## [0.10.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.9.0...v0.10.0) (2026-12-11)


### Features

* declarative room roles, entity capabilities, and de-hardcoded house catalogs ([#60](https://github.com/spelech/ha-presence-detection-designer/issues/60)) ([89010b6](https://github.com/spelech/ha-presence-detection-designer/commit/89010b67d1628781b9812b13c98c5558ae42db4b))

## [0.9.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.8.2...v0.9.0) (2026-12-08)


### Features

* **hmm:** retain live HMM & coordinator occupancy across config reloads and HA reboots ([#58](https://github.com/spelech/ha-presence-detection-designer/issues/58)) ([b962283](https://github.com/spelech/ha-presence-detection-designer/commit/b962283dcdd83ec100b3e692905513fc71fa0065))


### Bug Fixes

* **hmm:** treat Tapo edge vision as PIR-like and fix Laundry Room PIR decay/re-triggers ([#56](https://github.com/spelech/ha-presence-detection-designer/issues/56)) ([03f8d45](https://github.com/spelech/ha-presence-detection-designer/commit/03f8d4519627b7ed7da1289ed241b98bbef5147d))
* **mcp:** harden pdd_explain_room explanation fallback and add read-only automation completeness audit ([#59](https://github.com/spelech/ha-presence-detection-designer/issues/59)) ([be13db1](https://github.com/spelech/ha-presence-detection-designer/commit/be13db1d188b2a57997171a03cb139ebc2c573af))

## [0.8.2](https://github.com/spelech/ha-presence-detection-designer/compare/v0.8.1...v0.8.2) (2026-12-05)


### Bug Fixes

* **hmm,mcp:** invalidate HMM topology cache on room config & floorplan edits and fix `pdd_explain_room` ([#54](https://github.com/spelech/ha-presence-detection-designer/issues/54))
* **privacy:** replace personal floorplan defaults & hardcoded entities with generic starter floorplan and synthetic test fixtures ([#55](https://github.com/spelech/ha-presence-detection-designer/issues/55))

## [0.8.1](https://github.com/spelech/ha-presence-detection-designer/compare/v0.8.0...v0.8.1) (2026-12-05)


### Bug Fixes

* **release:** attach HACS zip in release-please and sync MCP server version ([#49](https://github.com/spelech/ha-presence-detection-designer/issues/49)) ([ef64523](https://github.com/spelech/ha-presence-detection-designer/commit/ef64523cb27e9bd4a7850a7727f718f8ed757cc8))
* **spatial,mcp:** strip keypad PIRs, preserve curated room configs, and fix configure_room ([#51](https://github.com/spelech/ha-presence-detection-designer/issues/51)) ([99f6d85](https://github.com/spelech/ha-presence-detection-designer/commit/99f6d856e02cacbf13bb9984449e4d5fea9b3141))

## [0.8.0](https://github.com/spelech/ha-presence-detection-designer/compare/v0.7.4...v0.8.0) (2026-12-04)


### Features

* **hmm:** formal HMM-01..06 requirements, normalized thresholds, topology spillover, fast self-correction & Tier-2 edge vision ([#46](https://github.com/spelech/ha-presence-detection-designer/issues/46)) ([2784cfa](https://github.com/spelech/ha-presence-detection-designer/commit/2784cfa2bd4943e6d3bc247de93af5c2318e3619))
* **mcp:** add shared PDD service layer, Streamable HTTP MCP endpoint, REST diagnostics parity, and usage telemetry (MCP-01..04) ([#45](https://github.com/spelech/ha-presence-detection-designer/issues/45)) ([a4b5c86](https://github.com/spelech/ha-presence-detection-designer/commit/a4b5c86fdda18ba3e1910d982cf83250bea42be7))
* **person:** single-owner ResidentPresenceResolver and EKF/HMM bounded liveness (PERSON-01..03, GUARD-01) ([#44](https://github.com/spelech/ha-presence-detection-designer/issues/44)) ([c506524](https://github.com/spelech/ha-presence-detection-designer/commit/c506524d1bc124fa2181e0b885fcd6fb27a468b7))
