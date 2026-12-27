# Grafana with this project's look, and a panel that can show a sentence instead of a gauge.
# The look is two files that Grafana's page loads at the end. They only touch the pages of this project, and only
# without the menu ("kiosk" in the address), so Grafana itself stays as it is. See docs/monitoring.md.
FROM grafana/grafana:13.4.1
USER root
# Outside /var/lib/grafana, because the volume there would hide it
RUN grafana cli --pluginsDir /opt/grafana-plugins plugins install marcusolsson-dynamictext-panel 6.3.1
COPY docker/grafana/theme /usr/share/grafana/public/lakehouse
RUN cd /usr/share/grafana/public \
 && version=$(cat lakehouse/theme.css lakehouse/theme.js | md5sum | cut -c1-8) \
 && sed -i -e "s#^  </head>#    <link rel=\"stylesheet\" href=\"public/lakehouse/theme.css?v=$version\" />\n  </head>#" \
           -e "s#^  </body>#    <script nonce=\"[[.Nonce]]\" defer src=\"public/lakehouse/theme.js?v=$version\"></script>\n  </body>#" views/index.html \
 && test "$(grep -c "public/lakehouse/theme" views/index.html)" = 2
ENV GF_PATHS_PLUGINS=/opt/grafana-plugins
# Dates as people write them, in charts and in the choice of a period. The default is 2026-12-27 00:30:00
ENV GF_DATE_FORMATS_FULL_DATE="D MMM YYYY, HH:mm" \
    GF_DATE_FORMATS_INTERVAL_HOUR="D MMM HH:mm" \
    GF_DATE_FORMATS_INTERVAL_DAY="D MMM" \
    GF_DATE_FORMATS_INTERVAL_MONTH="MMM YYYY"
USER grafana
