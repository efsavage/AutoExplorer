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
   # sav_cli pulls in sav_to_html, which prints a Pillow notice at import time.
   import sav_cli
from sav_data.somersloop import SOMERSLOOPS
from sav_data.mercerSphere import MERCER_SPHERES

SOMERSLOOP_ITEM = "/Game/FactoryGame/Prototype/WAT/Desc_WAT1.Desc_WAT1_C"
MERCER_SPHERE_ITEM = "/Game/FactoryGame/Prototype/WAT/Desc_WAT2.Desc_WAT2_C"
STACK_SIZE = 50  # in-game stack size for both items

ITEM_TYPES = {
   "Somersloop": (SOMERSLOOPS, SOMERSLOOP_ITEM),
   "Mercer Sphere": (MERCER_SPHERES, MERCER_SPHERE_ITEM),
}
_REMOVERS = {
   "Somersloop": sav_cli.removeSomersloop,
   "Mercer Sphere": sav_cli.removeMercerSphere,
}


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


def capacityFor(inventoryStacks, itemPath):
   """How many of itemPath fit: room in existing partial stacks plus empty slots."""
   capacity = 0
   for stack in inventoryStacks:
      slot = stack[0]
      if slot[0][0] != "Item" or slot[1][0] != "NumItems":
         continue
      if slot[0][1][0] == itemPath and 0 < slot[1][1] < STACK_SIZE:
         capacity += STACK_SIZE - slot[1][1]
      elif slot[0][1][0] == "":
         capacity += STACK_SIZE
   return capacity


def addItems(inventoryStacks, itemPath, count):
   """Top up existing stacks of itemPath, then fill empty slots. Returns (slotsUsed, leftover)."""
   remaining = count
   slotsUsed = 0

   for stack in inventoryStacks:
      if remaining <= 0:
         break
      slot = stack[0]
      if slot[0][0] != "Item" or slot[1][0] != "NumItems":
         continue
      if slot[0][1][0] == itemPath and 0 < slot[1][1] < STACK_SIZE:
         add = min(STACK_SIZE - slot[1][1], remaining)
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
         add = min(STACK_SIZE, remaining)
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


def collectAll(parsedSave, players, doSloops=True, doSpheres=True, log=print):
   """Collect remaining pickups into the given players' inventories.

   Pickups are collected nearest-first (distance to the closest selected
   player) and split round-robin among the selected players. When every
   selected inventory is full, the remaining pickups are left in the world
   untouched. Returns a list of TypeReport.
   """
   if not players:
      raise AutoExplorerError("No players selected.")

   wanted = []
   if doSloops:
      wanted.append("Somersloop")
   if doSpheres:
      wanted.append("Mercer Sphere")
   if not wanted:
      raise AutoExplorerError("Nothing selected to collect.")

   neededCells = [v[0] for label in wanted for v in ITEM_TYPES[label][0].values()]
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
   for label in wanted:
      locations, itemPath = ITEM_TYPES[label]
      remover = _REMOVERS[label]

      collectedSet = {c.pathName for level in parsedSave.levels for c in level.collectables2}
      uncollected = [p for p in locations if p not in collectedSet]
      already = len(locations) - len(uncollected)

      def distKey(pathName):
         position = locations[pathName][2]
         distances = [_distance(position, pl.position) for pl in players
                      if pl.position is not None]
         return min(distances) if distances else 0.0

      order = sorted(uncollected, key=distKey)

      capacities = [capacityFor(stacks, itemPath) for stacks in stacksByPlayer]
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
            removed = remover(parsedSave.levels, pathName)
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
            slotsUsed, rem = addItems(stacksByPlayer[j], itemPath, perPlayer[j])
            if rem:
               raise AutoExplorerError(
                  f"Internal error: {rem} x {label} did not fit {player.label}'s "
                  "inventory after capacity check. No file should be written.")
            perPlayerOut[player.label] = perPlayer[j]

      reports.append(TypeReport(label, len(locations), already, collectedNow,
                                leftover, failed, perPlayerOut))

      log(f"{label}s: {collectedNow} collected now, {already} already collected, "
          f"{len(locations)} total in world")
      for playerLabel, count in perPlayerOut.items():
         log(f"   {playerLabel}: +{count}")
      if leftover:
         log(f"   WARNING: inventories full - {leftover} x {label} left in the world "
             "(nearest ones were collected first)")
      if failed:
         log(f"   WARNING: {len(failed)} x {label} could not be collected: {failed[:3]} ...")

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
