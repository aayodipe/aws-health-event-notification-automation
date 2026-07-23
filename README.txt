AWS HEALTH EVENT AUTOMATION — RELEASE PACKAGE (July 2026)
=========================================================

Three folders. Read this first, then the README inside the folder you need.

  prod/            Production deployment. Real AWS Health events only.
  dev/             Development / test deployment, with everything needed to
                   exercise all three maintenance-script options.
  documentation/   Full technical documentation and the user guide.


prod/
-----
Deploy this to the production account(s).

  template.yaml               EventBridge rule listens to aws.health ONLY
                              (no synthetic test source). Dispatcher core
                              permissions are granted; add one statement per
                              maintenance procedure — the file shows where.
  src/health_notifier.py      Notifier Lambda (tracking numbers, cards, email)
  src/maintenance_automation.py  Automation Lambda
  src/pre_maintenance.sh      Dispatcher. The bundled-script allow-list is
                              empty — register your procedure names there.
  src/scripts/                Empty except a template. Put your own
                              procedures here.
  src/requirements.txt        Bundles the AWS CLI so bash can call `aws`

  Deploy:  sam build ; sam deploy --guided
           Stack name e.g. health-automation-prod. Confirm the SNS email
           subscription by CLI with --authenticate-on-unsubscribe true
           (see the documentation — this step matters).

  Note: no maintenance procedure runs until you add one and tag a server.
  Until then the system notifies only, which is a safe first state to run in.


dev/
----
Deploy this to a sandbox account for testing. Identical pipeline, plus:

  template.yaml               Also accepts source custom.health.test so
                              synthetic events can be injected
  src/scripts/web-standard.sh Sample procedure (snapshots volumes)
  src/scripts/db-special.sh   Sample procedure (simulated flush + snapshot +
                              audit tag) — proves per-server routing
  card-preview.json           Post to the webhook to preview the card design
  README-TEST.md              Step-by-step test procedure for all three options

  setup/                      Everything the three options need:
    make-test-event.ps1         Generates a synthetic Health event
    create-test-resources.ps1   Creates tagged test instances + SSM document
    teardown.ps1                Removes the test resources
    maintenance-doc.yaml        Option B: sample SSM runbook (snapshot + tag)
    stop-instance-doc.yaml      Option B: sample SSM runbook (stops the server)
    plant-script.json           Option C: Run Command payload that installs a
                                sample script onto a server

  Deploy:  sam build ; sam deploy --guided   (stack name e.g. health-automation-dev)
  Then follow README-TEST.md.

  The sample scripts and documents are TEST artefacts. Do not carry them into
  production — prod/ is already clean of them.


documentation/
--------------
  AWS-Health-Automation-Documentation.wiki   Full documentation, MediaWiki
                                             markup, for the wiki page
  AWS-Health-Automation-Documentation.docx   Same content as Word
  USER-GUIDE.md / USER-GUIDE.docx            Day-to-day guide for the team
  aws-health-automation-architecture.png     Architecture diagram. Upload to
                                             the wiki under THIS filename —
                                             the wiki page references it
  architecture.svg                           Editable source for the diagram

  Before publishing, fill in the two placeholders: the Owner line at the top
  of both documents, and the contacts section at the end of the user guide.


Open design items (agreed, not yet implemented)
-----------------------------------------------
  * Pre-maintenance lead time: procedures currently run AT the window start.
    Schedule them at startTime minus a lead time (30 minutes proposed) so the
    work completes before AWS begins its action.
  * Post-maintenance: after the instance returns, poll instance status until
    checks pass, then start the service named by a PostMaintenanceService tag.
  * Automated responses to issue events (as opposed to scheduled maintenance)
    are deliberately out of scope and would need their own tag and rules.
