SWIFT Database Transfer Wizard
==============================

Moves the SWIFT screening database to another environment (test, UAT,
production or a new server). Works with PostgreSQL 12 or later. The
PostgreSQL client tools are in the "pgtools" folder, so the computer that runs
the wizard needs nothing else installed.

Start it: double-click "Start Database Wizard.bat".


1. EXPORT (on the computer that has the database)
-------------------------------------------------
  - Choose "Export the database from this computer".
  - The connection is read from the SWIFT app configuration. Check it and press
    Test connection.
  - Keep "Leave out sign-in sessions and login history" ticked for a new
    environment.
  - Press Export. The package is saved in the "packages" folder:
        packages\swift_screening_<date>\database.dump
        packages\swift_screening_<date>\manifest.json  (row counts + checksum)


2. COPY
-------
  Copy this whole folder to the other computer (USB drive, network share, zip).
  The package holds your data: treat it as carefully as the database itself.


3. INSTALL (on the other computer, or any computer that can reach the server)
-----------------------------------------------------------------------------
  - Choose "Install a package on a PostgreSQL server". The package in
    "packages" is selected for you (or use Browse to open its manifest.json).
  - Enter the target server and an administrator login (for example postgres).
    The administrator password is used only during the install; it is not saved.
  - Name the database and the application login, and choose its password.
  - Optional: tick "Point the SWIFT app in this folder at the new database" and
    choose the SWIFT app folder. Its config\app_config.json is backed up first,
    then updated. Restart the SWIFT app afterwards.
  - Press Install.

  What the wizard does:
    - checks the package checksum (a damaged copy is refused)
    - creates the application login (or updates its password)
    - creates the database in UTF8, owned by the application login
    - loads all tables, data, functions, triggers and views in ONE transaction:
      if anything fails, nothing is kept and the empty database is removed
    - compares the row count of every table with the package
    - optionally updates the SWIFT app configuration

  If the database already exists the wizard stops, unless you tick
  "delete it and replace it with the package".


Logs
----
  Every run writes a log to the "logs" folder.


Command line (for scripted installs)
------------------------------------
  powershell -ExecutionPolicy Bypass -File SWIFT-Database-Wizard.ps1 -Mode Export ^
      -DbHost localhost -Port 5432 -Database swift_screening -User swift_app -Password ***

  powershell -ExecutionPolicy Bypass -File SWIFT-Database-Wizard.ps1 -Mode Install ^
      -Package packages\swift_screening_<date> -DbHost dbserver -Port 5432 ^
      -AdminUser postgres -AdminPassword *** -Database swift_screening ^
      -AppUser swift_app -AppPassword *** [-Replace] [-AppFolder "C:\SWIFT\APP"]
