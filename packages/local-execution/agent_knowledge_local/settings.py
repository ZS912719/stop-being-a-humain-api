"""Local operator settings and human reconciliation window; no network listener or host config rewriting."""

from agent_knowledge_contracts.contracts import RECONCILIATION_DECISIONS

from .errors import KnowledgeError
from .reconcile import ReconcileService


class SettingsController:
    def __init__(self, service):
        service.operator()
        self.service = service
        self.reconcile = ReconcileService(service.store)

    def projects(self):
        return self.service.team_status()["spaces"]

    def load(self, space_id):
        team = self.service._required_team(space_id)
        self.service._team_write(space_id)
        policy = team.get("unattended", {"enabled": False, "revision": 0})
        return {
            "space_id": space_id,
            "goal": team["goal"],
            "expected": policy["revision"],
            "enabled": policy["enabled"],
            "revision": policy["revision"],
        }

    def save(self, state, enabled, reason):
        return self.service.configure_unattended(state["space_id"], enabled, state["expected"], reason)

    def pending_reconciliations(self):
        return self.reconcile.list_pending()

    def reconciliation_detail(self, receipt_id):
        return self.reconcile.show(receipt_id)

    def resolve_reconciliation(self, receipt_id, decision, note):
        return self.reconcile.resolve(receipt_id, decision, note, self.service.identity.name)


class SettingsWindow:
    def __init__(self, root, controller, space_id=None):
        import tkinter as tk
        from tkinter import ttk

        self.root, self.controller, self.state = root, controller, None
        root.title("Agent Knowledge — Local Execution Settings & Reconciliation")
        root.minsize(680, 460)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        outer = ttk.Frame(root, padding=16)
        outer.grid(sticky="nsew")
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)
        ttk.Label(outer, text="Local execution operator console", font=("Segoe UI", 16, "bold")).grid(sticky="w")

        notebook = ttk.Notebook(outer)
        notebook.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        self.notebook = notebook

        frame = ttk.Frame(notebook, padding=16)
        frame.columnconfigure(0, weight=1)
        notebook.add(frame, text="Unattended Scheduling")

        ttk.Label(frame, text=f"State: {controller.service.store.location}", wraplength=620).grid(sticky="w", pady=(0, 12))
        ttk.Label(frame, text="Project").grid(sticky="w")
        self.project = tk.StringVar()
        projects = [p["space_id"] for p in controller.projects()]
        self.projects = ttk.Combobox(frame, textvariable=self.project, values=projects, state="readonly")
        self.projects.grid(sticky="ew", pady=(4, 12))
        self.projects.bind("<<ComboboxSelected>>", lambda event: self.reload())
        self.enabled = tk.BooleanVar(value=False)
        self.toggle = ttk.Checkbutton(frame, text="Allow unattended local scheduling", variable=self.enabled)
        self.toggle.grid(sticky="w", pady=(0, 8))
        ttk.Label(
            frame,
            text="Off by default. Only explicitly approved tasks, participants and budgets may run.\n"
            "External instructions still require user approval. Switching off revokes active run permissions.",
            wraplength=620,
            justify="left",
        ).grid(sticky="w", pady=(0, 14))
        ttk.Label(frame, text="Reason for this setting change").grid(sticky="w")
        self.reason = tk.StringVar()
        ttk.Entry(frame, textvariable=self.reason).grid(sticky="ew", pady=(4, 12))
        buttons = ttk.Frame(frame)
        buttons.grid(sticky="w")
        self.save_button = ttk.Button(buttons, text="Save settings", command=self.save)
        self.save_button.grid(row=0, column=0, padx=(0, 8))
        ttk.Button(buttons, text="Reload", command=self.reload).grid(row=0, column=1)
        self.status = tk.StringVar(value="Choose a configured project.")
        ttk.Label(frame, textvariable=self.status, wraplength=620, justify="left").grid(sticky="w", pady=(16, 0))

        reconcile_tab = ttk.Frame(notebook, padding=16)
        reconcile_tab.columnconfigure(0, weight=1)
        notebook.add(reconcile_tab, text="Human Reconciliation")
        self.reconcile_tab = reconcile_tab

        ttk.Label(
            reconcile_tab,
            text="Uncertain or boundary-violating executions never auto-replay or convert to completed.",
            wraplength=620,
            justify="left",
        ).grid(sticky="w", pady=(0, 10))
        ttk.Label(reconcile_tab, text="Pending execution receipt").grid(sticky="w")
        self.reconcile_id = tk.StringVar()
        self.reconcile_combo = ttk.Combobox(
            reconcile_tab, textvariable=self.reconcile_id, values=[], state="readonly"
        )
        self.reconcile_combo.grid(sticky="ew", pady=(4, 10))
        self.reconcile_combo.bind("<<ComboboxSelected>>", lambda event: self._load_selected_reconciliation())

        self.reconcile_summary = tk.StringVar(value="No pending execution receipts.")
        ttk.Label(reconcile_tab, textvariable=self.reconcile_summary, wraplength=620, justify="left").grid(
            sticky="w", pady=(0, 10)
        )

        ttk.Label(reconcile_tab, text="Human decision").grid(sticky="w")
        self.reconcile_decision = tk.StringVar(value="confirmed_failed")
        self.reconcile_decisions = ttk.Combobox(
            reconcile_tab,
            textvariable=self.reconcile_decision,
            values=sorted(RECONCILIATION_DECISIONS),
            state="readonly",
        )
        self.reconcile_decisions.grid(sticky="ew", pady=(4, 10))

        ttk.Label(reconcile_tab, text="Reconciliation note (required)").grid(sticky="w")
        self.reconcile_note = tk.StringVar()
        ttk.Entry(reconcile_tab, textvariable=self.reconcile_note).grid(sticky="ew", pady=(4, 12))

        rec_buttons = ttk.Frame(reconcile_tab)
        rec_buttons.grid(sticky="w")
        self.reconcile_button = ttk.Button(
            rec_buttons, text="Record human resolution", command=self.resolve_reconciliation
        )
        self.reconcile_button.grid(row=0, column=0, padx=(0, 8))
        ttk.Button(rec_buttons, text="Refresh", command=self.reload_reconciliations).grid(row=0, column=1)

        self.reconcile_status = tk.StringVar(value="")
        ttk.Label(reconcile_tab, textvariable=self.reconcile_status, wraplength=620, justify="left").grid(
            sticky="w", pady=(12, 0)
        )

        if space_id is not None:
            self.project.set(space_id)
        elif projects:
            self.project.set(projects[0])
        self.reload()
        self.reload_reconciliations()

    def reload(self):
        try:
            self.state = self.controller.load(self.project.get())
        except KnowledgeError as error:
            self.state = None
            self.enabled.set(False)
            self.toggle.state(["disabled"])
            self.save_button.state(["disabled"])
            self.status.set(str(error) + ". Initialize the project with configure_team first.")
            return
        self.toggle.state(["!disabled"])
        self.save_button.state(["!disabled"])
        self.enabled.set(self.state["enabled"])
        self.status.set(
            f"Consent revision: {self.state['revision']}. {self.state['goal']}\n"
            "Saving permits scheduling; use ak-local schedule create/run to start a reviewed run."
        )

    def save(self):
        if self.state is None:
            return
        try:
            result = self.controller.save(self.state, self.enabled.get(), self.reason.get())
        except KnowledgeError as error:
            self.status.set(str(error))
            return
        self.reload()
        self.reason.set("")
        if not result["record"]["current"]:
            self.status.set("Settings saved; Markdown update is pending. Reload team_status to retry.")

    def _load_selected_reconciliation(self):
        receipt_id = self.reconcile_id.get().strip()
        if not receipt_id:
            self.reconcile_summary.set("No pending execution receipts.")
            self.reconcile_button.state(["disabled"])
            return
        try:
            detail = self.controller.reconciliation_detail(receipt_id)
        except KnowledgeError as error:
            self.reconcile_summary.set(str(error))
            self.reconcile_button.state(["disabled"])
            return
        receipt = detail["receipt"]
        task = receipt["task_ref"]
        executor = receipt["executor"]
        self.reconcile_summary.set(
            f"Status: {receipt['status']} | Issue: {task['repository']}#{task['issue_number']} | "
            f"Executor: {executor['worker_id']}@{executor['device_id']} | "
            f"Artifacts: {len(receipt['artifacts'])}\n{receipt['summary']}"
        )
        self.reconcile_button.state(["!disabled"])

    def reload_reconciliations(self):
        pending = self.controller.pending_reconciliations()
        receipts = pending["execution_receipts"]
        legacy = pending["legacy_uncertain_mailbox_runs"]
        ids = [item["receipt_id"] for item in receipts]
        self.reconcile_combo["values"] = ids
        if ids:
            if self.reconcile_id.get() not in ids:
                self.reconcile_id.set(ids[0])
            self._load_selected_reconciliation()
        else:
            self.reconcile_id.set("")
            self.reconcile_summary.set("No pending execution receipts.")
            self.reconcile_button.state(["disabled"])
        if legacy:
            self.reconcile_status.set(
                f"Legacy uncertain mailbox runs present (read-only): {len(legacy)}. "
                "Inspect with ak-local legacy inspect."
            )
        elif not ids:
            self.reconcile_status.set("All execution receipts are reconciled.")
        else:
            self.reconcile_status.set(f"{len(ids)} receipt(s) awaiting human reconciliation.")

    def resolve_reconciliation(self):
        receipt_id = self.reconcile_id.get().strip()
        if not receipt_id:
            return
        try:
            record = self.controller.resolve_reconciliation(
                receipt_id, self.reconcile_decision.get(), self.reconcile_note.get()
            )
        except KnowledgeError as error:
            self.reconcile_status.set(str(error))
            return
        self.reconcile_note.set("")
        self.reload_reconciliations()
        self.reconcile_status.set(
            f"Recorded '{record['decision']}' for {record['receipt_id']} (receipt remains {record['preserved_receipt_status']})."
        )


def show_settings(service, space_id=None):
    try:
        import tkinter as tk
    except ImportError as error:
        raise KnowledgeError(
            "The settings GUI requires Python Tk support; use configure_unattended or ak-local reconcile via CLI otherwise"
        ) from error
    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise KnowledgeError(
            "Cannot open the local display; use configure_unattended or ak-local reconcile via CLI otherwise"
        ) from error
    SettingsWindow(root, SettingsController(service), space_id)
    root.mainloop()
