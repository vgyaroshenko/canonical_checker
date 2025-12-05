Це скрипт для перевірки того, чи очікувані канонікали відображаються на необхідних сторінках 

python3 -m venv .venv                                                                
source .venv/bin/activate
pip install requests beautifulsoup4
python check_canonical.py --input urls.csv --output canonical_report.csv --threads 20