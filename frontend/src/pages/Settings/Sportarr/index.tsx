import { FunctionComponent } from "react";
import { Button } from "@mantine/core";
import {
  useSportsLeagueModification,
  useSportsLeagues,
  useSportsLeagueTags,
} from "@/apis/hooks/sports";
import { useSystemSettings } from "@/apis/hooks/system";
import {
  Check,
  Chips,
  CollapseBox,
  Layout,
  Message,
  Number,
  PathMappingTable,
  Section,
  Selector,
  Slider,
  Text,
  URLTestButton,
} from "@/pages/Settings/components";
import { sportsEnabledKey } from "@/pages/Settings/keys";
import { timeoutOptions } from "./options";

const SettingsSportarrView: FunctionComponent = () => {
  const { data: settings } = useSystemSettings();
  const { data: leagues } = useSportsLeagues(
    {},
    { enabled: settings?.general.use_sportarr ?? false },
  );
  const updateLeagues = useSportsLeagueModification();
  const { data: leagueTags } = useSportsLeagueTags();
  const unassignedLeagues =
    leagues?.filter((league) => league.profileId === null) ?? [];
  const defaultProfile = settings?.general.league_default_profile;

  return (
    <Layout name="Sportarr">
      <Section header="Use Sportarr">
        <Check label="Enabled" settingKey={sportsEnabledKey}></Check>
      </Section>
      <CollapseBox settingKey={sportsEnabledKey}>
        <Section header="Host">
          <Text label="Address" settingKey="settings-sportarr-ip"></Text>
          <Message>Hostname or IPv4 Address</Message>
          <Number label="Port" settingKey="settings-sportarr-port"></Number>
          <Text
            label="Base URL"
            leftSection="/"
            settingKey="settings-sportarr-base_url"
            settingOptions={{
              onLoaded: (s) => s.sportarr.base_url?.slice(1) ?? "",
              onSubmit: (v) => "/" + v,
            }}
          ></Text>
          <Selector
            label="HTTP Timeout"
            options={timeoutOptions}
            settingKey="settings-sportarr-http_timeout"
          ></Selector>
          <Text label="API Key" settingKey="settings-sportarr-apikey"></Text>
          <Check label="Use SSL" settingKey="settings-sportarr-ssl"></Check>
          <CollapseBox settingKey="settings-sportarr-ssl" indent>
            <Check
              label="Verify SSL certificate"
              settingKey="settings-sportarr-verify_ssl"
            ></Check>
          </CollapseBox>
          <URLTestButton category="sportarr"></URLTestButton>
        </Section>
        <Section header="Options">
          <Slider
            label="Minimum Score For Sports Events"
            settingKey="settings-general-minimum_score_sports"
          ></Slider>
          <Message>
            Subtitles with a score below the minimum will not be downloaded
            automatically for sports events.
          </Message>
          <Chips
            label="Excluded Tags"
            settingKey="settings-sportarr-excluded_tags"
            data={leagueTags ?? []}
            sanitizeFn={(values: string[] | null) =>
              values?.map((item) => item.trim()).filter(Boolean)
            }
          ></Chips>
          <Message>
            Events from leagues with those tags (case sensitive) in Sportarr
            will be excluded from automatic download of subtitles.
          </Message>
          <Chips
            label="Excluded Sports"
            settingKey="settings-sportarr-excluded_sports"
            data={[
              ...new Set(
                leagues?.map((league) => league.sport).filter(Boolean) ?? [],
              ),
            ]}
            sanitizeFn={(values: string[] | null) =>
              values?.map((item) => item.trim()).filter(Boolean)
            }
          ></Chips>
          <Message>
            Events from leagues of those sports will be excluded from automatic
            download of subtitles. Sport is the closest a league has to a series
            type.
          </Message>
          <Check
            label="Download Only Monitored"
            settingKey="settings-sportarr-only_monitored"
          ></Check>
          <Message>
            Automatic download of subtitles will only happen for monitored
            events in Sportarr.
          </Message>
          <Check
            label="Sync Only Monitored Leagues"
            settingKey="settings-sportarr-sync_only_monitored_leagues"
          ></Check>
          <Check
            label="Sync Only Monitored Events"
            settingKey="settings-sportarr-sync_only_monitored_events"
          ></Check>
          <Message>
            Both are needed to skip unmonitored events during a sync. Skipped
            events stay in the database rather than being removed from it.
          </Message>
          <Message>
            Bazarr needs each league in its own folder. Turn on Create League
            Folders in Sportarr, under Settings, Media Management. Leagues
            without their own folder are skipped during a sync.
          </Message>
          <Check
            label="Use ffprobe Cache"
            settingKey="settings-sportarr-use_ffprobe_cache"
          ></Check>
          <Message>
            Reuse the stored media analysis when indexing subtitles instead of
            reading each file again.
          </Message>
        </Section>
        <Section header="League Profiles">
          <Message>
            Set the default league profile under Languages, on the Profiles tab.
            Apply it here to leagues that do not have a profile yet.
          </Message>
          <Button
            disabled={
              !settings?.general.league_default_enabled ||
              typeof defaultProfile !== "number" ||
              unassignedLeagues.length === 0
            }
            loading={updateLeagues.isPending}
            onClick={() => {
              if (typeof defaultProfile !== "number") return;
              updateLeagues.mutate({
                id: unassignedLeagues.map((league) => league.sportarrLeagueId),
                profileId: unassignedLeagues.map(() => defaultProfile),
              });
            }}
          >
            Apply default profile to {unassignedLeagues.length} unassigned
            leagues
          </Button>
        </Section>
        <Section header="Path Mappings">
          <PathMappingTable type="sportarr"></PathMappingTable>
        </Section>
      </CollapseBox>
    </Layout>
  );
};

export default SettingsSportarrView;
