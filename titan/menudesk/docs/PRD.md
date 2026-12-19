# MenuDesk — Product Requirements

## Problem
Small restaurants and cafes often price dishes by feel. Ingredient
prices move, waste is ignored, and a popular dish can quietly lose
money on every plate. Owners need a fast, private way to cost every
dish and see which prices must change.

## Target users
Owners and kitchen managers of small restaurants, cafes, bakeries and
food trucks who keep recipes in their head or in a spreadsheet.

## Goals
1. Cost any dish exactly, including per-ingredient waste.
2. Show food-cost % against a target (default 30%) and flag dishes
   over target in red, with a single alerts list.
3. Recommend the sale price (before and including 18% VAT) that puts
   a dish exactly on target.
4. Reprice the whole menu instantly when one ingredient price changes.
5. Rank the menu from most to least profitable.
6. Work fully offline, locally, with no account and no personal data.

## Non-goals
Inventory/stock levels, supplier ordering, POS integration, payroll,
multi-branch sync, and accounting. MenuDesk costs dishes; it is not
an ERP.

## Key user stories
- As an owner, I enter ingredients with price per kg/litre/piece and
  waste %, build dishes as recipes, and see cost and food-cost %.
- As an owner, when beef gets 10% more expensive I update one price
  and immediately see every affected dish and its new food-cost %.
- As an owner, I open the alerts list each week and reprice or
  re-engineer the dishes over target.
- As a manager, I export CSV for my accountant and re-import edited
  prices.
- As a Hebrew-speaking owner, I use the RTL web UI on the office PC.

## Success criteria
- Exact Decimal money math, verified by an extensive test suite.
- Demo menu loads in one command and shows one over-target dish.
- Zero third-party dependencies; runs on Python 3.11+.
