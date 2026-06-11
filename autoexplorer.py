#!/usr/bin/env python3
# AutoExplorer - collect every remaining Somersloop and Mercer Sphere in a
# Satisfactory 1.2 save into your inventory, skipping the scavenger hunt
# without cheating (the world's finite totals are preserved exactly).
#
# Run with no arguments for the graphical interface.
# Run with arguments for the command line interface (see --help).

import argparse
import os
import sys

# In a PyInstaller --windowed build there is no console; make stray prints harmless.
if sys.stdout is None:
   sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
   sys.stderr = open(os.devnull, "w")

import wat_core


# ---------------------------------------------------------------- CLI

def resolveHardDriveCategories(value):
   """Parse the --hard-drives argument into a tuple of canonical category names."""
   if value is None:
      return ()
   if value in ("", "all"):
      return wat_core.HARD_DRIVE_CATEGORIES
   aliases = {"free": "free", "resource": "resources", "resources": "resources",
              "power": "power", "powered": "power"}
   cats = []
   for token in value.split(","):
      key = token.strip().lower()
      if not key:
         continue
      if key not in aliases:
         sys.exit(f"ERROR: Unknown hard drive category '{token}'. "
                  "Valid: free, resources, power.")
      canonical = aliases[key]
      if canonical not in cats:
         cats.append(canonical)
   return tuple(cats)


def resolveLooseLoot(value):
   """Parse --loose-loot into None (skip), "all", or a list of readable item names."""
   if value is None:
      return None
   if value in ("", "all"):
      return "all"
   names = [token.strip() for token in value.split(",") if token.strip()]
   return names or "all"


def runCli():
   parser = argparse.ArgumentParser(
      prog="AutoExplorer",
      description="Collect all remaining Somersloops and Mercer Spheres (and "
                  "optionally hard drives) in a Satisfactory save into player "
                  "inventories (no duplication). "
                  "Run without arguments for the graphical interface.")
   parser.add_argument("inputSave", help="Existing .sav file to read")
   parser.add_argument("outputSave", nargs="?", default=None,
                       help="New .sav file to write (default: <input>_AutoExplorer.sav)")
   parser.add_argument("--players", default=None,
                       help="Comma-separated player names or ids to split the items "
                            "between (default: the only player; required if multiplayer)")
   parser.add_argument("--list-players", action="store_true",
                       help="List the players in the save and exit")
   parser.add_argument("--somersloops-only", action="store_true", help="Only collect Somersloops")
   parser.add_argument("--mercer-spheres-only", action="store_true", help="Only collect Mercer Spheres")
   parser.add_argument("--no-somersloops", action="store_true", help="Do not collect Somersloops")
   parser.add_argument("--no-mercer-spheres", action="store_true", help="Do not collect Mercer Spheres")
   parser.add_argument("--hard-drives", nargs="?", const="all", default=None, metavar="CATS",
                       help="Also collect hard drives (off by default). Optionally limit to "
                            "categories: a comma-separated list of free,resources,power "
                            "(e.g. --hard-drives free,power). Bare --hard-drives means all three.")
   parser.add_argument("--pay-costs", action=argparse.BooleanOptionalAction, default=True,
                       help="For resource-cost hard drives, deduct the repair materials and "
                            "only collect ones you can afford (default). Use --no-pay-costs "
                            "to collect them all for free.")
   parser.add_argument("--loose-loot", nargs="?", const="all", default=None, metavar="ITEMS",
                       help="Also collect loose dropped items lying in the world (off by "
                            "default). Optionally limit to a comma-separated list of item "
                            "names (e.g. --loose-loot \"Quickwire,Heavy Modular Frame\"). "
                            "Bare --loose-loot means every type. Only items in areas the save "
                            "has already loaded can be collected.")
   parser.add_argument("--list-loose-loot", action="store_true",
                       help="List the loose-loot item types available in the save and exit")
   parser.add_argument("--dry-run", action="store_true", help="Report what would change without writing")
   parser.add_argument("--same-time", action="store_true",
                       help="Keep the original save timestamp instead of bumping it by one second")
   args = parser.parse_args()

   if args.somersloops_only and args.mercer_spheres_only:
      sys.exit("ERROR: --somersloops-only and --mercer-spheres-only are mutually exclusive.")

   hardDriveCategories = resolveHardDriveCategories(args.hard_drives)
   looseLootSelection = resolveLooseLoot(args.loose_loot)
   if not os.path.isfile(args.inputSave):
      sys.exit(f"ERROR: Input save '{args.inputSave}' not found.")
   outputSave = args.outputSave or wat_core.defaultOutputPath(args.inputSave)
   if os.path.abspath(args.inputSave) == os.path.abspath(outputSave):
      sys.exit("ERROR: Output file must differ from input file (the original is never modified).")

   print(f"Reading {args.inputSave} ...")
   parsedSave = wat_core.loadSave(args.inputSave)
   players = wat_core.getPlayers(parsedSave)

   if args.list_players:
      for player in players:
         print(f"{player.playerId}  {player.label}")
      return

   if args.list_loose_loot:
      types = wat_core.looseLootTypes(parsedSave)
      if not types:
         print("No loose loot is reachable in this save (all areas unexplored or collected).")
      for t in types:
         absentNote = f", {t['absent']} more in unexplored areas" if t["absent"] else ""
         print(f"{t['name']}: {t['quantity']} items across {t['spots']} spots{absentNote}")
      return

   if not players:
      sys.exit("ERROR: No players found in this save. Load it in-game once so your "
               "character exists, save, and try again.")

   if args.players:
      selected = []
      for token in args.players.split(","):
         token = token.strip()
         match = next((p for p in players
                       if token == p.playerId or (p.name and token.lower() == p.name.lower())),
                      None)
         if match is None:
            sys.exit(f"ERROR: No player matched '{token}'. Players in this save:\n"
                     + "\n".join(f"   {p.playerId}  {p.label}" for p in players))
         if match not in selected:
            selected.append(match)
   elif len(players) == 1:
      selected = players
   else:
      sys.exit("ERROR: Multiplayer save; pick who gets the items with "
               "--players NAME[,NAME...] (or run without arguments for the GUI):\n"
               + "\n".join(f"   {p.playerId}  {p.label}" for p in players))

   doSloops = not args.mercer_spheres_only and not args.no_somersloops
   doSpheres = not args.somersloops_only and not args.no_mercer_spheres
   try:
      reports = wat_core.collectAll(parsedSave, selected,
                                    doSloops=doSloops, doSpheres=doSpheres,
                                    hardDriveCategories=hardDriveCategories,
                                    payHardDriveCosts=args.pay_costs,
                                    looseLootSelection=looseLootSelection)
   except wat_core.AutoExplorerError as error:
      sys.exit(f"ERROR: {error} No file was written.")

   if not any(r.collectedNow for r in reports):
      sys.exit("Nothing to do: everything is already collected. No file was written.")

   if args.dry_run:
      print("Dry run: no file written.")
      return

   wat_core.writeSave(parsedSave, outputSave, bumpTime=not args.same_time)


# ---------------------------------------------------------------- GUI

def runGui():
   import functools
   import queue
   import threading
   import tkinter as tk
   from tkinter import filedialog, messagebox, ttk

   class App:
      def __init__(self, root):
         self.root = root
         self.parsedSave = None
         self.players = []
         self.playerVars = []
         self.logQueue = queue.Queue()
         self.uiQueue = queue.Queue()  # callables to run on the UI thread

         root.title("AutoExplorer - Satisfactory Somersloop & Mercer Sphere collector")
         root.minsize(620, 480)
         main = ttk.Frame(root, padding=10)
         main.pack(fill="both", expand=True)

         fileRow = ttk.Frame(main)
         fileRow.pack(fill="x")
         ttk.Label(fileRow, text="Save file:").pack(side="left")
         self.savePathVar = tk.StringVar()
         ttk.Entry(fileRow, textvariable=self.savePathVar).pack(
            side="left", fill="x", expand=True, padx=5)
         ttk.Button(fileRow, text="Browse...", command=self.browseSave).pack(side="left")
         self.loadButton = ttk.Button(fileRow, text="Load", command=self.loadSave)
         self.loadButton.pack(side="left", padx=(5, 0))

         self.infoVar = tk.StringVar(value="Pick your save file and press Load.")
         ttk.Label(main, textvariable=self.infoVar, wraplength=580).pack(
            fill="x", pady=(8, 0))

         self.playersFrame = ttk.LabelFrame(
            main, text="Give the items to (split evenly between checked players)", padding=8)
         self.playersFrame.pack(fill="x", pady=(8, 0))
         ttk.Label(self.playersFrame, text="(load a save first)").pack(anchor="w")

         optionsFrame = ttk.LabelFrame(main, text="Collect", padding=8)
         optionsFrame.pack(fill="x", pady=(8, 0))
         self.sloopsVar = tk.BooleanVar(value=True)
         self.spheresVar = tk.BooleanVar(value=True)
         self.sloopsCheck = ttk.Checkbutton(optionsFrame, text="Somersloops",
                                            variable=self.sloopsVar)
         self.sloopsCheck.pack(side="left", padx=(0, 15))
         self.spheresCheck = ttk.Checkbutton(optionsFrame, text="Mercer Spheres",
                                             variable=self.spheresVar)
         self.spheresCheck.pack(side="left")

         # Hard drives are off by default; each repair category is its own checkbox.
         hardFrame = ttk.LabelFrame(
            main, text="Hard drives (off by default – each crash site gives one)", padding=8)
         hardFrame.pack(fill="x", pady=(8, 0))
         hardRow = ttk.Frame(hardFrame)
         hardRow.pack(fill="x", anchor="w")
         self.hardDriveVars = {}
         self.hardDriveChecks = {}
         for cat in wat_core.HARD_DRIVE_CATEGORIES:
            var = tk.BooleanVar(value=False)
            self.hardDriveVars[cat] = var
            chk = ttk.Checkbutton(hardRow, text=wat_core.HARD_DRIVE_CATEGORY_LABELS[cat],
                                  variable=var)
            chk.pack(side="left", padx=(0, 15))
            self.hardDriveChecks[cat] = chk
         self.payVar = tk.BooleanVar(value=True)
         ttk.Checkbutton(hardFrame,
                         text="Pay repair costs (only collect 'needs resources' drives you "
                              "can afford, and subtract the materials)",
                         variable=self.payVar).pack(anchor="w", pady=(4, 0))

         # Loose loot is off by default; the available item types appear after loading.
         looseFrame = ttk.LabelFrame(
            main, text="Loose loot lying in the world (off by default – pick item types)",
            padding=8)
         looseFrame.pack(fill="both", expand=True, pady=(8, 0))
         looseTop = ttk.Frame(looseFrame)
         looseTop.pack(fill="x")
         self.looseAllButton = ttk.Button(looseTop, text="Select all",
                                          command=self.selectAllLoose, state="disabled")
         self.looseAllButton.pack(side="left")
         self.looseNoneButton = ttk.Button(looseTop, text="Select none",
                                           command=self.selectNoLoose, state="disabled")
         self.looseNoneButton.pack(side="left", padx=(5, 0))
         self.looseHintVar = tk.StringVar(value="(load a save to list loose loot)")
         ttk.Label(looseTop, textvariable=self.looseHintVar).pack(side="left", padx=(10, 0))
         # Scrollable checklist of item types.
         looseCanvasFrame = ttk.Frame(looseFrame)
         looseCanvasFrame.pack(fill="both", expand=True, pady=(4, 0))
         self.looseCanvas = tk.Canvas(looseCanvasFrame, height=110, highlightthickness=0)
         looseScroll = ttk.Scrollbar(looseCanvasFrame, orient="vertical",
                                     command=self.looseCanvas.yview)
         self.looseInner = ttk.Frame(self.looseCanvas)
         self.looseInner.bind(
            "<Configure>",
            lambda e: self.looseCanvas.configure(scrollregion=self.looseCanvas.bbox("all")))
         self.looseCanvas.create_window((0, 0), window=self.looseInner, anchor="nw")
         self.looseCanvas.configure(yscrollcommand=looseScroll.set)
         self.looseCanvas.pack(side="left", fill="both", expand=True)
         looseScroll.pack(side="right", fill="y")
         self.looseVars = {}

         outRow = ttk.Frame(main)
         outRow.pack(fill="x", pady=(8, 0))
         ttk.Label(outRow, text="Write new save as:").pack(side="left")
         self.outPathVar = tk.StringVar()
         ttk.Entry(outRow, textvariable=self.outPathVar).pack(
            side="left", fill="x", expand=True, padx=5)
         ttk.Button(outRow, text="Browse...", command=self.browseOutput).pack(side="left")

         self.collectButton = ttk.Button(main, text="Collect!", command=self.collect,
                                         state="disabled")
         self.collectButton.pack(pady=10)

         self.logText = tk.Text(main, height=12, state="disabled", wrap="word")
         self.logText.pack(fill="both", expand=True)

         root.after(100, self.pollLog)

      # ---------------- helpers

      def log(self, message):
         self.logQueue.put(str(message))

      def onUiThread(self, callback, *args):
         """Schedule a callback on the UI thread (safe from worker threads)."""
         self.uiQueue.put(functools.partial(callback, *args))

      def pollLog(self):
         try:
            while True:
               line = self.logQueue.get_nowait()
               self.logText.configure(state="normal")
               self.logText.insert("end", line + "\n")
               self.logText.see("end")
               self.logText.configure(state="disabled")
         except queue.Empty:
            pass
         try:
            while True:
               self.uiQueue.get_nowait()()
         except queue.Empty:
            pass
         self.root.after(100, self.pollLog)

      def setBusy(self, busy):
         state = "disabled" if busy else "normal"
         self.loadButton.configure(state=state)
         self.collectButton.configure(
            state="disabled" if busy or self.parsedSave is None else "normal")

      def selectAllLoose(self):
         for var in self.looseVars.values():
            var.set(True)

      def selectNoLoose(self):
         for var in self.looseVars.values():
            var.set(False)

      def browseSave(self):
         path = filedialog.askopenfilename(
            title="Pick your Satisfactory save",
            initialdir=wat_core.defaultSaveDir(),
            filetypes=[("Satisfactory saves", "*.sav"), ("All files", "*.*")])
         if path:
            self.savePathVar.set(path)
            self.loadSave()

      def browseOutput(self):
         current = self.outPathVar.get()
         path = filedialog.asksaveasfilename(
            title="Where to write the new save",
            initialdir=os.path.dirname(current) if current else wat_core.defaultSaveDir(),
            initialfile=os.path.basename(current) if current else "",
            defaultextension=".sav",
            filetypes=[("Satisfactory saves", "*.sav")])
         if path:
            self.outPathVar.set(path)

      # ---------------- load

      def loadSave(self):
         path = self.savePathVar.get().strip()
         if not path or not os.path.isfile(path):
            messagebox.showerror("AutoExplorer", "Pick an existing .sav file first.")
            return
         self.parsedSave = None
         self.setBusy(True)
         self.infoVar.set("Reading save... (large saves can take a minute)")
         threading.Thread(target=self._loadWorker, args=(path,), daemon=True).start()

      def _loadWorker(self, path):
         try:
            parsedSave = wat_core.loadSave(path, quiet=True)
            players = wat_core.getPlayers(parsedSave)
            remaining = wat_core.remainingCounts(parsedSave)
            hardDrives = wat_core.hardDriveCounts(parsedSave)
            looseTypes = wat_core.looseLootTypes(parsedSave)
         except Exception as error:
            self.onUiThread(self._loadFailed, error)
            return
         self.onUiThread(self._loadDone, path, parsedSave, players, remaining,
                         hardDrives, looseTypes)

      def _loadFailed(self, error):
         self.setBusy(False)
         self.infoVar.set("Failed to read that save.")
         messagebox.showerror("AutoExplorer", f"Could not read the save:\n{error}")

      def _loadDone(self, path, parsedSave, players, remaining, hardDrives, looseTypes):
         self.parsedSave = parsedSave
         self.players = players
         self.loadedPath = path
         self.outPathVar.set(wat_core.defaultOutputPath(path))

         for child in self.playersFrame.winfo_children():
            child.destroy()
         self.playerVars = []
         if not players:
            ttk.Label(self.playersFrame,
                      text="No players found - load this save in-game once, save, "
                           "and try again.").pack(anchor="w")
         for player in players:
            var = tk.BooleanVar(value=True)
            self.playerVars.append(var)
            ttk.Checkbutton(self.playersFrame, text=player.label,
                            variable=var).pack(side="left", padx=(0, 15))

         # Show how many of each hard drive category are still out there.
         for cat, (rem, total) in hardDrives.items():
            label = f"{wat_core.HARD_DRIVE_CATEGORY_LABELS[cat]} ({rem} left)"
            self.hardDriveChecks[cat].configure(text=label)

         # Rebuild the loose-loot checklist from what's reachable in this save.
         for child in self.looseInner.winfo_children():
            child.destroy()
         self.looseVars = {}
         reachable = [t for t in looseTypes if t["spots"] > 0]
         unreachableOnly = sum(1 for t in looseTypes if t["spots"] == 0)
         absentTotal = sum(t["absent"] for t in looseTypes)
         if reachable:
            for t in reachable:
               var = tk.BooleanVar(value=False)
               self.looseVars[t["name"]] = var
               text = f"{t['name']}  ({t['quantity']} in {t['spots']} spots)"
               ttk.Checkbutton(self.looseInner, text=text, variable=var).pack(anchor="w")
            self.looseAllButton.configure(state="normal")
            self.looseNoneButton.configure(state="normal")
            hint = f"{len(reachable)} types reachable here"
            if absentTotal:
               hint += f"; {absentTotal} pickups are in unexplored areas (not collectable yet)"
            self.looseHintVar.set(hint)
         else:
            ttk.Label(self.looseInner,
                      text="No loose loot is reachable yet - explore more in-game, "
                           "save, and reload.").pack(anchor="w")
            self.looseAllButton.configure(state="disabled")
            self.looseNoneButton.configure(state="disabled")
            self.looseHintVar.set("")
         self.looseCanvas.yview_moveto(0)

         info = ", ".join(f"{label}s left in the world: {rem} of {total}"
                          for label, (rem, total) in remaining.items())
         session = parsedSave.saveFileInfo.sessionName
         self.infoVar.set(f"Session '{session}' - {info}")
         self.log(f"Loaded {path}")
         self.setBusy(False)

      # ---------------- collect

      def collect(self):
         if self.parsedSave is None:
            return
         selected = [p for p, var in zip(self.players, self.playerVars) if var.get()]
         if not selected:
            messagebox.showerror("AutoExplorer", "Check at least one player.")
            return
         categories = tuple(cat for cat in wat_core.HARD_DRIVE_CATEGORIES
                            if self.hardDriveVars[cat].get())
         looseNames = [name for name, var in self.looseVars.items() if var.get()]
         looseSelection = looseNames if looseNames else None
         if not (self.sloopsVar.get() or self.spheresVar.get() or categories or looseSelection):
            messagebox.showerror("AutoExplorer", "Check at least one thing to collect.")
            return
         outPath = self.outPathVar.get().strip()
         if not outPath:
            messagebox.showerror("AutoExplorer", "Pick an output file name.")
            return
         if os.path.abspath(outPath) == os.path.abspath(self.loadedPath):
            messagebox.showerror("AutoExplorer",
                                 "The output file must be different from the input "
                                 "file - your original save is never modified.")
            return
         if os.path.exists(outPath) and not messagebox.askyesno(
               "AutoExplorer", f"{os.path.basename(outPath)} already exists. Overwrite it?"):
            return
         self.setBusy(True)
         threading.Thread(
            target=self._collectWorker,
            args=(selected, self.sloopsVar.get(), self.spheresVar.get(), categories,
                  self.payVar.get(), looseSelection, outPath),
            daemon=True).start()

      def _collectWorker(self, selected, doSloops, doSpheres, categories,
                         payCosts, looseSelection, outPath):
         try:
            reports = wat_core.collectAll(self.parsedSave, selected,
                                          doSloops=doSloops, doSpheres=doSpheres,
                                          hardDriveCategories=categories,
                                          payHardDriveCosts=payCosts,
                                          looseLootSelection=looseSelection,
                                          log=self.log)
            if not any(r.collectedNow for r in reports):
               self.onUiThread(self._collectNothing)
               return
            wat_core.writeSave(self.parsedSave, outPath, quiet=True, log=self.log)
         except Exception as error:
            self.onUiThread(self._collectFailed, error)
            return
         self.onUiThread(self._collectDone, reports, outPath)

      def _collectNothing(self):
         self.parsedSave = None
         self.setBusy(False)
         messagebox.showinfo("AutoExplorer",
                             "Everything is already collected - nothing to do. "
                             "No file was written.")

      def _collectFailed(self, error):
         self.parsedSave = None  # state may be half-modified; force a fresh Load
         self.setBusy(False)
         self.log(f"ERROR: {error}")
         messagebox.showerror("AutoExplorer", f"Collection failed, no file was written:\n{error}")

      def _collectDone(self, reports, outPath):
         self.parsedSave = None  # force a fresh Load before running again
         self.setBusy(False)
         lines = []
         warnings = []
         for r in reports:
            split = ", ".join(f"{name}: +{count}" for name, count in r.perPlayer.items())
            countText = f"{r.collectedNow} collected"
            if r.quantityNow != r.collectedNow:
               countText = f"{r.collectedNow} spots / {r.quantityNow} items collected"
            lines.append(f"{r.label}: {countText}" + (f"  ({split})" if split else ""))
            if r.unaffordable:
               warnings.append(
                  f"{r.unaffordable} x {r.label} were skipped because no one could afford "
                  "the repair materials. Stockpile the materials (or untick 'Pay repair "
                  "costs') and rerun to get them.")
            if r.leftover:
               warnings.append(
                  f"{r.leftover} x {r.label} would not fit and were left in the world "
                  "(the nearest ones were collected first). Free up inventory space, "
                  "load the new save in-game, save again, and rerun to get the rest.")
            if r.absent:
               warnings.append(
                  f"{r.absent} loose pickups of {r.label} are in areas your save hasn't "
                  "loaded yet, so they can't be granted. Visit those areas in-game, save, "
                  "and reload to reveal them.")
            if r.failed:
               warnings.append(f"{len(r.failed)} x {r.label} could not be collected "
                               "(unexpected - please report this).")
         lines.append(f"\nWrote: {outPath}")
         self.log("Done.")
         if warnings:
            messagebox.showwarning("AutoExplorer - finished with warnings",
                                   "\n".join(lines) + "\n\n" + "\n\n".join(warnings))
         else:
            messagebox.showinfo("AutoExplorer - finished", "\n".join(lines))

   root = tk.Tk()
   try:
      from tkinter import ttk as _ttk
      style = _ttk.Style(root)
      if "vista" in style.theme_names():
         style.theme_use("vista")
   except Exception:
      pass
   App(root)
   root.mainloop()


if __name__ == "__main__":
   if len(sys.argv) > 1:
      runCli()
   else:
      runGui()
