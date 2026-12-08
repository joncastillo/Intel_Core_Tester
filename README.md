# Intel_Core_Tester

Finds failing cores on 13th and 14th Gen Intel Core desktop processors. It runs
the same job over and over, pinned to one core at a time, and counts crashes,
hangs and wrong answers per core. Single Python file, Windows 10/11, Python 3.9
or newer, no extra packages.

It has two goals:

1. Find a BIOS workaround that makes the system stable again, such as capping
   or disabling the failing core, and confirm by re-testing that it worked.
2. Give you evidence for Intel support if you choose the warranty route: a
   plain-text report naming the failing core, the tests that ran and the blue
   screens Windows recorded.

These chips (mostly i7 and i9 K-series) degrade at high boost voltage: Intel
traced it to a clock tree circuit in each core that ages under high voltage and
heat, called it "Vmin Shift Instability", and shipped microcode 0x125, 0x129
and 0x12B to stop further damage. The updates do not repair a core that has
already degraded. Intel extended the warranty by two years, and several class
actions were filed in 2024. A damaged chip often passes all-core stress tests,
because every core then runs at a lower clock; the errors appear when one core
boosts to its maximum. On the i9-14900K this was written for, 15,000 all-core
compiles ran clean while one core at a time found a P-core failing about one
run in nine.


## Affected Processors

The 24 desktop models Intel covers with the two-year extended warranty:

| | 13th Gen | 14th Gen |
|---|---|---|
| Core i9 | 13900KS, 13900K, 13900KF, 13900F, 13900 | 14900KS, 14900K, 14900KF, 14900F, 14900 |
| Core i7 | 13700K, 13700KF, 13790F, 13700F, 13700 | 14700K, 14700KF, 14790F, 14700F, 14700 |
| Core i5 | 13600K, 13600KF | 14600K, 14600KF |

Laptop chips and the other Core i5 models are not on Intel's list.


## Usage

Save your work and close heavy programs first; a faulty CPU can blue-screen.
Then, from the repository folder:

```
python coretest.py
```

That is all. It runs, in order:

1. All cores busy at once for 10 minutes.
2. One core at a time, 50 rounds over every core.
3. The report, with any faulty core flagged and what to do about it.

If the PC crashes, just log back in: the test continues by itself after 60
seconds. Running `python coretest.py` again also continues an unfinished test.

At the end it saves two files and prints where they are:

- `report.txt`: in plain words, what was found, the speed limits the BIOS is
  applying, what to do next, and the per-core details.
- `intel-support-report.txt`: the evidence for a warranty claim. It lists
  your system, the tests that ran, which cores failed and how often, and the
  blue screens Windows recorded, with blanks for your batch (FPO) and serial
  (ATPO) numbers. It is plain text, ready to paste into Intel's support form.

After changing a BIOS setting, run `python coretest.py` again. The new report
compares itself with your previous test automatically.

Nothing else needs installing: the test job is built in (hashing, compression,
maths, and Python's own compiler on a generated program, which is then run).

Options, if you need them:

- `--pcores-only`: test only the P-cores in the one-core phase (faster).
- `--rounds N`: rounds of the one-core phase (default 50).
- `--parallel-minutes N`: length of the all-core phase (default 10, 0 skips it).
- `--new`: start a fresh test instead of continuing an unfinished one.


## Test Steps

1. It runs the job once first. If it cannot run, it stops there and records
   nothing.
2. It reads the CPU layout from Windows, splits it into P-cores and E-cores,
   and records the CPU, board, BIOS, microcode, RAM speed and recent blue
   screens. Everything goes into a session folder under
   `%LOCALAPPDATA%\cpu-coretest\sessions\`.
   It also measures each core's top speed under a one-core load (about 30
   seconds). That shows any speed cap the BIOS applies, and whether it is on
   one core or all of them. Power and voltage limits cannot be read from
   Windows, so they are not shown.
3. All-core phase (10 minutes, `--parallel-minutes`): one worker per logical
   processor, each locked to its own processor, running the job in a loop.
4. One-core phase (50 rounds, `--rounds`, `--pcores-only` to skip E-cores):
   the job is locked to one core (both threads of a P-core, or one E-core),
   run once, then the next core, round after round.
5. Each run is a separate process. A start line is flushed to disk first, then
   the result: ok, crash, or timeout (120 s, `--timeout`), with the run time.
6. The job always gives the same answer on a healthy core, so the most common
   answer is taken as correct and any other answer is marked wrong.
7. Before testing, it adds a small file to your Startup folder so that after a
   crash the test continues 60 seconds after you log in (Ctrl+C cancels). The
   file removes itself when the test finishes. The unfinished run is checked
   against the Windows event log: a blue screen in the one-core phase counts
   against that core, a power-off does not count. A core that causes two blue
   screens is skipped, and the session stops after three.
8. A core is flagged faulty when it has at least two errors and a binomial
   test puts the chance of that many errors below 1% at the rest of the chip's
   error rate. Each core's speed is also compared with others of its type, so
   a core capped in the BIOS shows up as slower.
9. The report is printed and saved in the session folder. For one faulty P-core it
   suggests capping that core about 5 ratio steps lower (55 on an i9-14900K),
   then 2 more, then disabling it. On ASUS boards such as the ROG Strix
   Z790-I, it gives the exact settings:
   - Ai Tweaker: leave Performance Core Ratio on Auto.
   - Under Specific Performance Core, for Performance Core4 (if P4 failed):
     set Specific Ratio Limit to 55 and leave Specific Voltage on Auto. Auto
     lowers the voltage to match the lower ratio.
   - To disable the core: Advanced > CPU Configuration > Per P-Core Control.
   It also checks for microcode 0x12B or newer, warns against undervolting while
   errors continue, and points to RAM, ring or power settings when the errors
   are spread across cores. A separate `intel-support-report.txt` holds the
   facts only, without tuning advice, for an Intel support request.
10. When you run it again after a BIOS change, the report compares each core
    with your previous test of the same job: its speed (a capped core is
    slower) and its errors before and after.

Advanced: to test with a program you know crashes, add
`--workload cmd --cmd "<full command line>"` (see `python coretest.py run --help`).
Unit tests: `python -m unittest -v test_coretest`. Not affiliated with Intel;
a clean result means this job found nothing, not that the CPU is healthy.


## Articles

- Tom's Hardware, Alderon Games reports a near 100% crash rate on 13th/14th Gen:
  https://www.tomshardware.com/pc-components/cpus/game-publisher-claims-100-crash-rate-with-intel-cpus-alderon-games-says-company-sells-defective-13th-and-14th-gen-chips
- PC Gamer, Alderon moves its servers to AMD:
  https://pcgamer.com/hardware/processors/dino-survival-game-developer-is-switching-all-its-servers-to-amd-which-experience-100-times-fewer-crashes-compared-to-intel-because-its-only-a-matter-of-time-before-affected-cpus-fail
- The Register, Level1Techs crash data:
  https://www.theregister.com/on-prem/2024/07/13/intel-accused-of-selling-defective-raptor-lake-cpus/1314415
- HotHardware, Level1Techs and Gamers Nexus investigations:
  https://hothardware.com/news/intel-defective-cpu-investigation
- Intel, root cause statement:
  https://community.intel.com/t5/Blogs/Tech-Innovation/Client/Intel-Core-13th-and-14th-Gen-Desktop-Instability-Root-Cause/post/1633239
- Tom's Hardware, Intel finds the root cause:
  https://www.tomshardware.com/pc-components/cpus/intel-finds-root-cause-of-cpu-crashing-and-instability-errors-prepares-new-and-final-microcode-update
- The Register, microcode 0x12B:
  https://www.theregister.com/2024/09/26/intel_0x12b_raptor_lake/
- Intel, warranty policy with the list of extended-warranty processors:
  https://www.intel.com/content/www/us/en/support/articles/000024255/processors.html
- Tom's Hardware, extended warranty details:
  https://www.tomshardware.com/pc-components/cpus/intel-releases-extended-warranty-details-for-13th-and-14th-gen-chips-list-includes-core-i5-i7-and-i9-processors
- The Register, class action filed August 2024 in San Jose:
  https://www.theregister.com/2024/08/01/intel_raptor_lake_lawsuit/
- AboutLawsuits.com, details of the August 2024 class action:
  https://www.aboutlawsuits.com/intel-raptor-lake-class-action-lawsuit-core-13th-and-14th-generation-processors-defective/
- TechSpot, class action filed November 2024:
  https://www.techspot.com/news/105470-intel-sued-over-instability-issues-raptor-lake-cpus.html
- The Register, November 2024 lawsuit over the voltage defect:
  https://www.theregister.com/on-prem/2024/11/06/intel-faces-lawsuit-over-raptor-lake-voltage-issues/422771
- OpenClassActions, consolidated case in Delaware (1:24-cv-01258):
  https://openclassactions.com/lawsuits/product-liability/intel-raptor-lake-processor-instability-class-action-lawsuit.php
