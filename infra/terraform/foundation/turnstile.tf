locals {
  # Public identifier of the existing widget; it ships in the sign-in page.
  turnstile_site_key = "0x4AAAAAAFUaR73ufpHqICsr"

  # The production sign-in hosts. The widget refuses tokens solved on other
  # hosts. Keep them in alphabetical order: the adopted dashboard list came back
  # in that order, and a list in another order shows as a change on every plan.
  turnstile_hostnames = [
    "evermatter.ai",
    "substratesystems.io",
  ]
}

# The widget for the Evermatter sign-in on the Substrate web app. Its secret is
# a sensitive attribute held in remote state and is never an output. The block
# adopts the widget made by hand; it is inert once the widget is in state.
import {
  to = cloudflare_turnstile_widget.signin
  id = "${var.cloudflare_account_id}/${local.turnstile_site_key}"
}

resource "cloudflare_turnstile_widget" "signin" {
  account_id = var.cloudflare_account_id
  name       = "substratesystems.io"
  mode       = "managed"
  region     = "world"
  domains    = local.turnstile_hostnames

  # The adopted widget's live settings, set so that a plan shows no change.
  bot_fight_mode  = false
  clearance_level = "no_clearance"
  ephemeral_id    = false
  offlabel        = false

  # Destroying it breaks every sign-in until a new site key is redeployed.
  lifecycle {
    prevent_destroy = true
  }
}
