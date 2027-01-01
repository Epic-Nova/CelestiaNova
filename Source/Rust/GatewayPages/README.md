# Epic Nova gateway pages

Both Rust services render the same standalone German pages. The [Novaverse design guide](https://github.com/Epic-Nova/Novaverse-Website/blob/e673a6b8ce471f2f2c9e786529a02b0dbccc963d/DESIGN.md), production colours, button dimensions and header inform [page.html](src/page.html). The CSS and 253 static stars need no framework. The compiled service supplies all assets. Neither page calls the website, DNS providers, telemetry, font servers or the portal in the background.

- HTTP 503 shows `REF_GTW`. The empty relative link retries the current GET in the browser. The service never echoes the requested path, query, token or upstream response.
- HTTP 403 offers the configured profile portal. The public host never proxies the internal destination. A WireGuard profile is a prerequisite, and the page cannot inspect the user's device.
- The public dashboard uses a contact-only 403. Configure `{"dashboard.network.epicnova.net":"owner-contact"}` in `GATEWAY_VPN_PORTALS` on a direct Rust Gateway or `NOVA_INGRESS_VPN_PORTALS` on the Rust ingress. Add that hostname to the listener certificate and ingress host list, outside all upstream routing groups. The renderer rejects a portal URL for this host. A dashboard listener allows at most 3 requests per socket peer and 30 total per one-second window before rendering. The usual ValveCore checks still apply.
- The first track moves toward the gateway. The second stops at the failure marker or lock. CSS pauses both when the user selects the pause control. With reduced motion the tracks are static from the first render.
- The JSON form retains the error code and request ID. Only the HTML policy permits embedded font and image data. Scripts, remote assets, frames and form submission stay disabled.

## Preview and test

From [this directory](.) use the locked dependencies and an installed Chromium and Node.js with Playwright available. `CHROMIUM` overrides the default `/usr/bin/chromium`. The example uses reserved test domains and writes only the two named files inside the selected directory.

```sh
out=$(mktemp -d)
cargo test --locked
cargo run --locked --example responses -- "$out"
node tests/rendered.cjs "$out/new-503.html" "$out/new-vpn.html" "$out/screens"
```

The [browser test](tests/rendered.cjs) serves the generated documents locally through Playwright with the actual response status and content security policy. It checks all three widths, long hosts, font loading, portal URLs, animation, pause, reduced motion and resource isolation. The separate [ingress test](../../../Extensions/Services/Infrastructure/NovaLoadBalancerService/Tests/test_ingress.py) verifies the real TLS responses.

The [Ubuntu owner](../../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/OWNER-DASHBOARD-NOTICE.md) serves the identical standalone dashboard response through a dedicated public nginx listener. Its static body omits per-request timestamps and identifiers. To regenerate the checked-in export after changing the template, run this from the crate directory.

```sh
cargo run --locked --quiet --example dashboard > ../../../Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/owner/dashboard.html
```

## Bundled assets

The [navigation icon](https://github.com/Epic-Nova/Novaverse-Website/blob/e673a6b8ce471f2f2c9e786529a02b0dbccc963d/public/images/epic-nova-nav.png) is Epic Nova's existing artwork. The [SIL Open Font License](src/assets/OFL.txt) applies to both font subsets and is included in each HTML response.

| Asset | Input package | Subset |
| --- | --- | --- |
| Display | `@fontsource/barlow-condensed@6.0.1` | Latin 700 normal, characters in both German headings |
| Body | `@fontsource-variable/plus-jakarta-sans@6.0.1` | Latin normal, static weight 500, printable ASCII, middle dot and German letters |

The assets were generated with FontTools 4.57.0 and Brotli. Use `fonttools varLib.instancer` for the static body weight, then `pyftsubset --flavor=woff2 --no-hinting`. Refresh the heading subset if changing either title. Verify the notices and rerun the tests. The page budget of 64 KiB includes both fonts, the icon and the license.
