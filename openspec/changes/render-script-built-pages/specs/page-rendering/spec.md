## ADDED Requirements

### Requirement: A page with too little text is rendered

On a deployment column that offers rendering, the service SHALL render a fetched page when its main text is absent or shorter than the limit on the page's provider row. The existing rules for robots.txt, reservations, paid pages and redirects SHALL pass first. The service SHALL file the rendering only when its visible text is longer than the main text it had.

#### Scenario: A page built by a script
- **WHEN** a person saves a link to a page whose HTML holds no text and whose script shows a report
- **THEN** the call reports `saved_rendered`, and the Source's text holds the report

#### Scenario: A short ordinary page
- **WHEN** a page's HTML holds one short paragraph and no script adds text
- **THEN** the call reports `saved`, and the Source keeps the HTML

#### Scenario: A page behind a paywall
- **WHEN** a script inserts the mark that the page is not free
- **THEN** the call reports `saved_link_only`, and nothing of the rendering is kept

### Requirement: The agent can ask for a rendering

`save_source` with `options={"render": true}` SHALL render the page whatever the length of its main text, under the same rules. When the rendering shows text, the service SHALL file it. A deployment that does not render SHALL keep the outcome it has without the option and SHALL give the reason.

#### Scenario: A consent notice in the HTML
- **WHEN** the HTML holds a long consent notice and the agent asks for a rendering
- **THEN** the call reports `saved_rendered` with the text that the page shows

### Requirement: A rendering is labelled as one

`saved_rendered` SHALL mean that the Source holds a picture and the visible text as this server's browser showed them, and not the site's own file. The Source SHALL hold the address, the final address, the time, the browser version, the number of refused requests, and that no sign-in was used. The reply and the Source SHALL say when the picture or the text was cut.

#### Scenario: A very tall page
- **WHEN** a page is taller than the picture limit
- **THEN** the reply and the Source say that the picture was cut

#### Scenario: A question about the original
- **WHEN** an agent asks whether the Source holds the site's original file
- **THEN** the reply and the Source's provenance say that it holds a rendering

### Requirement: A rendered page cannot reach the person's network

The browser SHALL run in a network namespace whose only way out is the service's proxy. The proxy SHALL accept only HTTPS tunnels. It SHALL resolve a name once, SHALL require every resolved address to be public, and SHALL connect to an address that it checked. This SHALL hold without any setting of the browser.

#### Scenario: A page that looks for local services
- **WHEN** a page's script calls a loopback, a private and a link-local address by fetch, image, WebSocket and WebRTC
- **THEN** no listener at those addresses receives anything

#### Scenario: A name that changes its answer
- **WHEN** a name resolves to a public address at first and to a loopback address afterwards
- **THEN** no connection reaches the loopback address

### Requirement: A rendered page cannot read or leave anything

The browser SHALL see the system, its own program files and one empty scratch folder, and no home folder, vault or state folder. No process and no file of a rendering SHALL remain after it ends, also when the service stops during it. A rendering SHALL start without cookies, accounts or a profile.

#### Scenario: A page that asks for a local file
- **WHEN** a page tries to open a file in the person's home folder
- **THEN** it gets nothing, because the file does not exist for that browser

#### Scenario: The service stops during a rendering
- **WHEN** the service ends while a page is being rendered
- **THEN** the browser ends too, and its scratch folder is removed by the next start at the latest

### Requirement: The browser keeps its own sandbox

The service SHALL start the browser only with its own sandbox on. When the sandbox or the namespaces cannot start, the service SHALL NOT render the page.

#### Scenario: A host that refuses namespaces
- **WHEN** the host does not allow a process to create namespaces
- **THEN** no browser starts, and the reply says that this server cannot show pages that need scripts, and why

### Requirement: A rendering behaves honestly towards sites

The browser SHALL send Evermatter's User-Agent and SHALL NOT hide that it is automated. The service SHALL read `robots.txt` of each origin that the page calls and SHALL NOT send a request that it disallows. The page SHALL NOT move to another site. The service SHALL NOT answer a bot check or sign in.

#### Scenario: A data address that robots.txt disallows
- **WHEN** a page's script calls an address that its origin's `robots.txt` disallows
- **THEN** that address receives no request, and the Source says that requests were refused

#### Scenario: A page that moves to another site
- **WHEN** a script sends the page to another site
- **THEN** nothing is rendered, and the reply gives that reason

### Requirement: Renderings are bounded

A server SHALL run one rendering at a time. It SHALL limit a rendering's time, memory, transferred bytes, connections, hosts, picture size and text length, and SHALL end one that passes its time or memory limit. A page that never stops loading SHALL be captured before the time limit and labelled so. The call SHALL still answer within 10 seconds.

#### Scenario: A page that uses memory without bound
- **WHEN** a page allocates memory until it passes the limit
- **THEN** the rendering ends, the save keeps the outcome it has without rendering, and the reply gives the reason

#### Scenario: A page that never rests
- **WHEN** a page sends requests without end
- **THEN** the service files what the page shows at the capture time and says that the page was still loading

### Requirement: A missing part is named

When a page needed a rendering and the server could not give it, the reply SHALL keep the outcome without rendering and SHALL name the missing part and what to do. A save SHALL NOT download a browser. A failed browser download SHALL NOT fail an install or an upgrade. `doctor` SHALL report the browser, its version and whether the isolation starts.

#### Scenario: No browser on the server
- **WHEN** a page needs a rendering and the browser is not installed
- **THEN** the save keeps today's outcome, and the reply says that the browser is missing and which command installs it

#### Scenario: Rendering switched off
- **WHEN** the owner sets `render: off`
- **THEN** no page is rendered from the next save on, without a release

### Requirement: A repeat save does not render twice

A link whose Source holds a rendering SHALL answer `already_saved`. A link whose Source holds the page's HTML SHALL be rendered only when the agent asks for it, and the reply SHALL then name both Sources.

#### Scenario: The same link again
- **WHEN** a person saves a link whose Source already holds a rendering
- **THEN** the call answers `already_saved`, and no browser starts
