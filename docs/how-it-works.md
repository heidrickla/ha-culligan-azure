# How it works

## Why this exists

Culligan moved newer softeners off Ayla Networks and onto an Azure IoT Hub. The established community integration targets Ayla and does not reach this hardware. Culligan publishes no API documentation for the replacement.

This integration talks to `uniapi.culliganiot.com`, the same REST API the Culligan Connect app uses. The protocol was reverse-engineered from the Android app; see [`docs/culligan_azure_api.md`](culligan_azure_api.md) for the full write-up.

No local option exists. The softener itself speaks MQTT over TLS directly to an Azure IoT Hub and validates its certificate chain properly, so it cannot be intercepted or redirected. It also exposes no open ports. Cloud polling is the only integration point.

## How it updates

The integration polls. One `GET /device/registry` per cycle returns the device list and all telemetry, so an update costs a single request; the default interval is 120 seconds and the [options](configuration.md#options) change it. Every control and action triggers an extra poll after the command so the entity shows the device's response.

Sign-in tokens are re-obtained when the API rejects one (it does so after roughly 27 minutes despite advertising an hour), which is what the app itself does. A rejected password stops polling and starts re-authentication.
