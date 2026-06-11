#!/usr/bin/env python3
# AutoExplorer core: collect every remaining Somersloop and Mercer Sphere in a
# Satisfactory 1.2 save into one or more players' inventories.
#
# Collection mirrors what the game does when you pick an item up in person:
# the world actor is removed and recorded in its world-partition cell's
# collectables (destroyed-actor) list, and one item is added to an inventory.
# Nothing is ever duplicated; the world's finite totals are preserved.
#
# Built on GreyHak's sat_sav_parse (GPL-3), vendored in vendor/sat_sav_parse.

import contextlib
import copy
import io
import math
import os
import sys
from collections import Counter

if getattr(sys, "frozen", False):
   # PyInstaller bundle: the vendored modules are compiled into the bundle.
   pass
else:
   sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "vendor", "sat_sav_parse"))

import sav_parse
import sav_to_resave
with contextlib.redirect_stdout(io.StringIO()):
   # sav_cli/sav_to_html print a Pillow notice at import time.
   import sav_cli
   import sav_to_html
from sav_data.somersloop import SOMERSLOOPS
from sav_data.mercerSphere import MERCER_SPHERES
from sav_data.crashSites import CRASH_SITES

SOMERSLOOP_ITEM = "/Game/FactoryGame/Prototype/WAT/Desc_WAT1.Desc_WAT1_C"
MERCER_SPHERE_ITEM = "/Game/FactoryGame/Prototype/WAT/Desc_WAT2.Desc_WAT2_C"
HARD_DRIVE_ITEM = "/Game/FactoryGame/Resource/Environment/CrashSites/Desc_HardDrive.Desc_HardDrive_C"

WAT_STACK = 50          # in-game stack size for Somersloops and Mercer Spheres
HARD_DRIVE_STACK = 100  # in-game stack size for Hard Drives
STACK_SIZE = WAT_STACK  # backwards-compatible default

ITEM_TYPES = {
   "Somersloop": (SOMERSLOOPS, SOMERSLOOP_ITEM),
   "Mercer Sphere": (MERCER_SPHERES, MERCER_SPHERE_ITEM),
}
_REMOVERS = {
   "Somersloop": sav_cli.removeSomersloop,
   "Mercer Sphere": sav_cli.removeMercerSphere,
}

# Hard drives come from crash sites, which fall into three repair categories.
HARD_DRIVE_CATEGORIES = ("free", "resources", "power")
HARD_DRIVE_CATEGORY_LABELS = {
   "free": "no repair needed",
   "resources": "needs resources",
   "power": "needs power",
}


def crashSiteCategory(details):
   """Classify a crash site by what its hard drive costs to retrieve."""
   if "cost" in details:
      return "resources"
   if "power" in details:
      return "power"
   return "free"


class AutoExplorerError(Exception):
   pass


class PlayerInfo:
   def __init__(self, playerId, name, characterPlayer, inventoryPath, position):
      self.playerId = playerId
      self.name = name
      self.characterPlayer = characterPlayer
      self.inventoryPath = inventoryPath
      self.position = position  # (x, y, z) in cm, or None if unknown

   @property
   def label(self):
      return self.name if self.name else f"Player {self.playerId}"


class TypeReport:
   def __init__(self, label, total, already, collectedNow, leftover, failed, perPlayer):
      self.label = label
      self.total = total
      self.already = already
      self.collectedNow = collectedNow
      self.leftover = leftover          # uncollected because all inventories filled
      self.failed = failed              # list of pathNames that could not be collected
      self.perPlayer = perPlayer        # {player label: count}


def defaultSaveDir():
   """Best directory to start a file dialog in: the game's save folder."""
   base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "FactoryGame", "Saved", "SaveGames")
   if os.path.isdir(base):
      candidates = []
      for entry in os.listdir(base):
         sub = os.path.join(base, entry)
         if os.path.isdir(sub) and any(f.lower().endswith(".sav") for f in os.listdir(sub)):
            candidates.append(sub)
      if candidates:
         return max(candidates, key=os.path.getmtime)
      return base
   return os.path.expanduser("~")


def defaultOutputPath(inputPath):
   root, ext = os.path.splitext(inputPath)
   return f"{root}_AutoExplorer{ext or '.sav'}"


def loadSave(path, quiet=False):
   if quiet:
      with contextlib.redirect_stdout(io.StringIO()):
         return sav_parse.readFullSaveFile(path)
   return sav_parse.readFullSaveFile(path)


def getPlayers(parsedSave):
   players = []
   positions = {}
   for level in parsedSave.levels:
      for header in level.actorAndComponentObjectHeaders:
         if isinstance(header, sav_parse.ActorHeader) and ".Char_Player_C_" in header.instanceName:
            positions[header.instanceName] = tuple(header.position)

   for paths in sav_cli.getPlayerPaths(parsedSave.levels):
      characterPlayer = paths[1]
      inventoryPath = paths[2]
      playerId = characterPlayer[characterPlayer.rfind("_") + 1:]
      name = sav_cli.getPlayerName(parsedSave.levels, characterPlayer)
      players.append(PlayerInfo(playerId, name, characterPlayer, inventoryPath,
                                positions.get(characterPlayer)))
   return players


def remainingCounts(parsedSave):
   """{type label: (remainingInWorld, total)} without modifying anything."""
   collectedSet = {c.pathName for level in parsedSave.levels for c in level.collectables2}
   out = {}
   for label, (locations, itemPath) in ITEM_TYPES.items():
      remaining = sum(1 for pathName in locations if pathName not in collectedSet)
      out[label] = (remaining, len(locations))
   return out


def findInventoryStacks(parsedSave, inventoryPath):
   for level in parsedSave.levels:
      for object in level.objects:
         if object.instanceName == inventoryPath:
            return sav_parse.getPropertyValue(object.properties, "mInventoryStacks")
   return None


def hardDriveCounts(parsedSave):
   """{category: (remainingCollectible, total)} for the three crash-site categories."""
   _inSave, notOpened, openDrive, _empty, _dismantled = sav_to_html.getCrashSiteState(parsedSave.levels)
   collectible = set(notOpened) | set(openDrive)
   out = {}
   for cat in HARD_DRIVE_CATEGORIES:
      catSites = [p for p, v in CRASH_SITES.items() if crashSiteCategory(v[3]) == cat]
      remaining = sum(1 for p in catSites if p in collectible)
      out[cat] = (remaining, len(catSites))
   return out


def capacityFor(inventoryStacks, itemPath, stackSize=STACK_SIZE):
   """How many of itemPath fit: room in existing partial stacks plus empty slots."""
   capacity = 0
   for stack in inventoryStacks:
      slot = stack[0]
      if slot[0][0] != "Item" or slot[1][0] != "NumItems":
         continue
      if slot[0][1][0] == itemPath and 0 < slot[1][1] < stackSize:
         capacity += stackSize - slot[1][1]
      elif slot[0][1][0] == "":
         capacity += stackSize
   return capacity


def addItems(inventoryStacks, itemPath, count, stackSize=STACK_SIZE):
   """Top up existing stacks of itemPath, then fill empty slots. Returns (slotsUsed, leftover)."""
   remaining = count
   slotsUsed = 0

   for stack in inventoryStacks:
      if remaining <= 0:
         break
      slot = stack[0]
      if slot[0][0] != "Item" or slot[1][0] != "NumItems":
         continue
      if slot[0][1][0] == itemPath and 0 < slot[1][1] < stackSize:
         add = min(stackSize - slot[1][1], remaining)
         slot[1] = ["NumItems", slot[1][1] + add]
         remaining -= add
         slotsUsed += 1

   for stack in inventoryStacks:
      if remaining <= 0:
         break
      slot = stack[0]
      if slot[0][0] != "Item" or slot[1][0] != "NumItems":
         continue
      if slot[0][1][0] == "":
         add = min(stackSize, remaining)
         slot[0] = ["Item", [itemPath, 1]]
         slot[1] = ["NumItems", add]
         remaining -= add
         slotsUsed += 1

   return slotsUsed, remaining


def ensureLevelsExist(parsedSave, neededLevelNames):
   """Create empty sublevel entries for world-partition cells not yet in the save.

   The save only contains an entry for a cell once it has been streamed in.
   The game itself writes empty entries (no actors, no objects, empty
   collectables) for such cells, so a synthetic empty entry is identical to
   what the game would produce. Returns the number of entries created.
   """
   existing = {level.levelName for level in parsedSave.levels}
   missing = sorted(n for n in set(neededLevelNames) if n not in existing)
   if not missing:
      return 0

   tocCells = set()
   for (partitionName, i, gridHex, partitionLevels) in parsedSave.partitions:
      for (levelName, lhex) in partitionLevels:
         tocCells.add(levelName)
   unknown = [n for n in missing if n not in tocCells]
   if unknown:
      raise AutoExplorerError(
         f"{len(unknown)} location cell(s) are not in this save's world partition "
         f"table (different game version or map?), e.g. {unknown[:3]}.")

   # Clone the level metadata the game wrote for existing cells of this save.
   lsvCounts = Counter(level.levelSaveVersion for level in parsedSave.levels
                       if level.levelName is not None)
   levelSaveVersion = lsvCounts.most_common(1)[0][0]
   sovdCounts = Counter()
   sovdByRepr = {}
   for level in parsedSave.levels:
      if level.levelName is None or level.saveObjectVersionData is None:
         continue
      key = repr(level.saveObjectVersionData)
      sovdCounts[key] += 1
      sovdByRepr[key] = level.saveObjectVersionData
   sovd = sovdByRepr[sovdCounts.most_common(1)[0][0]] if sovdCounts else None

   insertAt = len(parsedSave.levels) - 1  # the persistent level must stay last
   for levelName in missing:
      newLevel = sav_parse.Level(levelName, [], None, [], [], levelSaveVersion,
                                 [], copy.deepcopy(sovd))
      parsedSave.levels.insert(insertAt, newLevel)
      insertAt += 1
   return len(missing)


def _distance(a, b):
   return math.dist(a, b)


class _CollectJob:
   """One kind of collectible to gather: where the items are and how to take them."""
   def __init__(self, label, itemPath, stackSize, locations, remaining, already, remover):
      self.label = label
      self.itemPath = itemPath
      self.stackSize = stackSize
      self.locations = locations    # pathName -> (root, rotation, position, details)
      self.remaining = remaining    # pathNames still collectible (the world still has them)
      self.already = already        # how many of this kind were collected before
      self.remover = remover        # (levels, pathName) -> bool
      self.total = len(locations)


def _removeCrashSite(levels, pathName):
   root, _rotation, position, _details = CRASH_SITES[pathName]
   return sav_cli.removeInstance(levels, "Hard Drive crash site", root, pathName, position)


def _buildJobs(parsedSave, doSloops, doSpheres, hardDriveCategories):
   jobs = []

   if doSloops or doSpheres:
      collectedSet = {c.pathName for level in parsedSave.levels for c in level.collectables2}
      for enabled, label in ((doSloops, "Somersloop"), (doSpheres, "Mercer Sphere")):
         if not enabled:
            continue
         locations, itemPath = ITEM_TYPES[label]
         remaining = [p for p in locations if p not in collectedSet]
         jobs.append(_CollectJob(label, itemPath, WAT_STACK, locations, remaining,
                                 len(locations) - len(remaining), _REMOVERS[label]))

   if hardDriveCategories:
      cats = set(hardDriveCategories)
      unknown = cats - set(HARD_DRIVE_CATEGORIES)
      if unknown:
         raise AutoExplorerError(f"Unknown hard drive categories: {sorted(unknown)}")
      sites = {p: v for p, v in CRASH_SITES.items() if crashSiteCategory(v[3]) in cats}
      _inSave, notOpened, openDrive, openEmpty, dismantled = \
         sav_to_html.getCrashSiteState(parsedSave.levels)
      collectible = (set(notOpened) | set(openDrive))
      looted = (set(openEmpty) | set(dismantled))
      remaining = [p for p in sites if p in collectible]
      already = sum(1 for p in sites if p in looted)
      catText = ", ".join(HARD_DRIVE_CATEGORY_LABELS[c] for c in HARD_DRIVE_CATEGORIES if c in cats)
      jobs.append(_CollectJob(f"Hard Drive ({catText})", HARD_DRIVE_ITEM, HARD_DRIVE_STACK,
                              sites, remaining, already, _removeCrashSite))

   return jobs


def collectAll(parsedSave, players, doSloops=True, doSpheres=True,
               hardDriveCategories=(), log=print):
   """Collect remaining pickups into the given players' inventories.

   Pickups are collected nearest-first (distance to the closest selected
   player) and split round-robin among the selected players. When every
   selected inventory is full, the remaining pickups are left in the world
   untouched. ``hardDriveCategories`` is a subset of HARD_DRIVE_CATEGORIES
   (empty means do not touch hard drives). Returns a list of TypeReport.
   """
   if not players:
      raise AutoExplorerError("No players selected.")

   jobs = _buildJobs(parsedSave, doSloops, doSpheres, hardDriveCategories)
   if not jobs:
      raise AutoExplorerError("Nothing selected to collect.")

   # Only world-partition cells (hash-named) can be synthesized; the persistent
   # level is always present, and any site living there is already a real actor.
   neededCells = set()
   for job in jobs:
      for pathName in job.remaining:
         root = job.locations[pathName][0]
         if root and root != "Persistent_Level":
            neededCells.add(root)
   created = ensureLevelsExist(parsedSave, neededCells)
   if created:
      log(f"Created {created} empty world-partition cell entries for unvisited areas")

   stacksByPlayer = []
   for player in players:
      stacks = findInventoryStacks(parsedSave, player.inventoryPath)
      if stacks is None:
         raise AutoExplorerError(f"Could not find inventory for {player.label}.")
      stacksByPlayer.append(stacks)

   reports = []
   for job in jobs:
      def distKey(pathName, job=job):
         position = job.locations[pathName][2]
         distances = [_distance(position, pl.position) for pl in players
                      if pl.position is not None]
         return min(distances) if distances else 0.0

      order = sorted(job.remaining, key=distKey)

      capacities = [capacityFor(stacks, job.itemPath, job.stackSize) for stacks in stacksByPlayer]
      perPlayer = [0] * len(players)
      failed = []
      leftover = 0
      nextPlayer = 0
      quiet = io.StringIO()

      for idx, pathName in enumerate(order):
         target = None
         for k in range(len(players)):
            candidate = (nextPlayer + k) % len(players)
            if perPlayer[candidate] < capacities[candidate]:
               target = candidate
               break
         if target is None:
            leftover = len(order) - idx
            break
         with contextlib.redirect_stdout(quiet):
            removed = job.remover(parsedSave.levels, pathName)
         if removed:
            perPlayer[target] += 1
            nextPlayer = (target + 1) % len(players)
         else:
            failed.append(pathName)

      collectedNow = sum(perPlayer)
      assert collectedNow + leftover + len(failed) == len(order)

      perPlayerOut = {}
      for j, player in enumerate(players):
         if perPlayer[j]:
            slotsUsed, rem = addItems(stacksByPlayer[j], job.itemPath, perPlayer[j], job.stackSize)
            if rem:
               raise AutoExplorerError(
                  f"Internal error: {rem} x {job.label} did not fit {player.label}'s "
                  "inventory after capacity check. No file should be written.")
            perPlayerOut[player.label] = perPlayer[j]

      reports.append(TypeReport(job.label, job.total, job.already, collectedNow,
                                leftover, failed, perPlayerOut))

      log(f"{job.label}: {collectedNow} collected now, {job.already} already collected, "
          f"{job.total} total in world")
      for playerLabel, count in perPlayerOut.items():
         log(f"   {playerLabel}: +{count}")
      if leftover:
         log(f"   WARNING: inventories full - {leftover} x {job.label} left in the world "
             "(nearest ones were collected first)")
      if failed:
         log(f"   WARNING: {len(failed)} could not be collected: {failed[:3]} ...")

   return reports


def writeSave(parsedSave, outPath, bumpTime=True, validate=True, quiet=False, log=print):
   if bumpTime:
      parsedSave.saveFileInfo.saveDateTimeInTicks += sav_parse.TICKS_IN_SECOND
   log(f"Writing {outPath} ...")
   if quiet:
      with contextlib.redirect_stdout(io.StringIO()):
         sav_to_resave.saveFile(parsedSave, outPath)
   else:
      sav_to_resave.saveFile(parsedSave, outPath)
   if validate:
      # Round-trip the new file through the parser to be sure it is well-formed.
      loadSave(outPath, quiet=quiet)
      log("Validation successful.")
