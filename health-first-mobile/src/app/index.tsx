import React, { useState, useEffect, useCallback } from 'react';
import {
  StyleSheet,
  Text,
  View,
  ActivityIndicator,
  TextInput,
  TouchableOpacity,
  Alert,
  ScrollView,
  RefreshControl,
  Modal,
  Switch,
  Linking,
} from 'react-native';
import * as Location from 'expo-location';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { Ionicons } from '@expo/vector-icons';

const TOKEN_KEY = 'healthfirst_auth_token';
const OFFLINE_QUEUE_KEY = 'healthfirst_offline_attendance_queue';
const CACHED_SCHEDULES_KEY = 'healthfirst_cached_schedules';
const CACHED_HISTORY_KEY = 'healthfirst_cached_history';
const FALLBACK_CAREGIVER_ID = 2;
const SERVER_IP = '172.27.225.244'; // Replace with your active PC IPv4 if on hotspot

type TabName = 'shift' | 'history' | 'profile';

interface Client {
  full_name: string;
  phone_number?: string;
  residential_address?: string;
  residence_lat?: string | number | null;
  residence_lng?: string | number | null;
  geofence_radius_m?: number;
  emergency_contact_name?: string;
  emergency_contact_phone?: string;
}

interface Assignment {
  client: Client;
}

interface ScheduleData {
  id: number;
  shift_type: 'Live-in' | 'Live-out';
  start_date: string;
  end_date: string;
  daily_start_time: string;
  daily_end_time: string;
  checked_in_today?: boolean;
  checked_out_today?: boolean;
  assignment: Assignment;
}

interface HistoryItem {
  id: number;
  date: string;
  client_name: string;
  shift_type: string;
  check_in_time: string | null;
  check_out_time: string | null;
  has_care_report?: boolean;
}

interface QueuedAttendanceItem {
  id: string;
  action: 'check-in' | 'check-out';
  scheduleId: number;
  latitude: number;
  longitude: number;
  accuracy: number | null;
  captured_at: string;
  notes: string;
}

interface PendingActionModal {
  action: 'check-in' | 'check-out';
  schedule: ScheduleData;
}

const CONDITION_OPTIONS = ['Excellent', 'Good', 'Fair', 'Poor', 'Needs Attention'];

function calculateDistanceMeters(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number
): number {
  const R = 6371000;
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(toRad(lat1)) *
      Math.cos(toRad(lat2)) *
      Math.sin(dLon / 2) *
      Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return Math.round(R * c);
}

function parseMinutesFromHHMM(timeStr: string): number | null {
  if (!timeStr) return null;
  const parts = timeStr.split(':');
  if (parts.length < 2) return null;
  const hours = Number(parts[0]);
  const minutes = Number(parts[1]);
  if (Number.isNaN(hours) || Number.isNaN(minutes)) return null;
  return hours * 60 + minutes;
}

function formatDurationMinutes(totalMins: number): string {
  const abs = Math.max(0, Math.round(totalMins));
  const h = Math.floor(abs / 60);
  const m = abs % 60;
  if (h > 0 && m > 0) return `${h}h ${m}m`;
  if (h > 0) return `${h}h`;
  return `${m}m`;
}

function getShiftWindowStatus(
  schedule: ScheduleData,
  now: Date
): { label: string; tone: 'upcoming' | 'active' | 'ending' | 'ended' } {
  const todayStr = now.toISOString().split('T')[0];

  if (schedule.start_date && todayStr < schedule.start_date) {
    return { label: `Starts on ${schedule.start_date}`, tone: 'upcoming' };
  }
  if (schedule.end_date && todayStr > schedule.end_date) {
    return { label: 'Block ended', tone: 'ended' };
  }

  const startMins = parseMinutesFromHHMM(schedule.daily_start_time);
  const endMins = parseMinutesFromHHMM(schedule.daily_end_time);
  if (startMins === null || endMins === null) {
    return { label: 'Scheduled today', tone: 'active' };
  }

  const currentMins = now.getHours() * 60 + now.getMinutes();

  // Overnight shift (e.g., 19:00 - 07:00)
  if (endMins <= startMins) {
    if (currentMins >= startMins || currentMins <= endMins) {
      const minsLeft =
        currentMins >= startMins
          ? 24 * 60 - currentMins + endMins
          : endMins - currentMins;
      if (minsLeft <= 45) {
        return {
          label: `Ending in ${formatDurationMinutes(minsLeft)}`,
          tone: 'ending',
        };
      }
      return {
        label: `Active Window · ${formatDurationMinutes(minsLeft)} left`,
        tone: 'active',
      };
    }
    const minsUntilStart = startMins - currentMins;
    return {
      label: `Starts in ${formatDurationMinutes(minsUntilStart)}`,
      tone: 'upcoming',
    };
  }

  // Standard daytime shift
  if (currentMins < startMins) {
    const minsUntilStart = startMins - currentMins;
    return {
      label: `Starts in ${formatDurationMinutes(minsUntilStart)}`,
      tone: 'upcoming',
    };
  }

  if (currentMins <= endMins) {
    const minsLeft = endMins - currentMins;
    if (minsLeft <= 45) {
      return {
        label: `Ending in ${formatDurationMinutes(minsLeft)}`,
        tone: 'ending',
      };
    }
    return {
      label: `Active Window · ${formatDurationMinutes(minsLeft)} left`,
      tone: 'active',
    };
  }

  return { label: 'Daily window ended', tone: 'ended' };
}

export default function App() {
  const [token, setToken] = useState<string | null>(null);
  const [isCheckingAuth, setIsCheckingAuth] = useState(true);
  const [activeTab, setActiveTab] = useState<TabName>('shift');
  const [nowClock, setNowClock] = useState<Date>(() => new Date());

  const [username, setUsername] = useState('innovativeideas');
  const [password, setPassword] = useState('@DAN434af800');
  const [loginLoading, setLoginLoading] = useState(false);

  const [caregiverId, setCaregiverId] = useState<number>(FALLBACK_CAREGIVER_ID);
  const [caregiverName, setCaregiverName] = useState<string>('Caregiver');

  // Multi-shift & offline cache state
  const [schedules, setSchedules] = useState<ScheduleData[]>([]);
  const [checkedInMap, setCheckedInMap] = useState<Record<number, boolean>>({});
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [isOfflineData, setIsOfflineData] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // History filter & search state
  const [historySearch, setHistorySearch] = useState('');
  const [onlyPendingReports, setOnlyPendingReports] = useState(false);

  // Live GPS preview state
  const [currentCoords, setCurrentCoords] = useState<{ lat: number; lng: number } | null>(null);
  const [locatingPreview, setLocatingPreview] = useState(false);

  // Action & Notes modal state
  const [activeActionScheduleId, setActiveActionScheduleId] = useState<number | null>(null);
  const [pendingAction, setPendingAction] = useState<PendingActionModal | null>(null);
  const [shiftNoteInput, setShiftNoteInput] = useState('');
  const [offlineQueue, setOfflineQueue] = useState<QueuedAttendanceItem[]>([]);
  const [isSyncing, setIsSyncing] = useState(false);

  // Care Report Modal State
  const [reportTarget, setReportTarget] = useState<HistoryItem | null>(null);
  const [clientCondition, setClientCondition] = useState<string>('Good');
  const [tasksCompleted, setTasksCompleted] = useState<string>('');
  const [caregiverNotes, setCaregiverNotes] = useState<string>('');
  const [issuesReported, setIssuesReported] = useState<boolean>(false);
  const [submittingReport, setSubmittingReport] = useState<boolean>(false);

  // Update live clock every 30 seconds for shift countdowns
  useEffect(() => {
    const timer = setInterval(() => setNowClock(new Date()), 30000);
    return () => clearInterval(timer);
  }, []);

  const saveQueue = async (items: QueuedAttendanceItem[]) => {
    setOfflineQueue(items);
    try {
      await AsyncStorage.setItem(OFFLINE_QUEUE_KEY, JSON.stringify(items));
    } catch (err) {
      console.error('Failed to persist offline queue:', err);
    }
  };

  const refreshLiveLocationPreview = useCallback(async () => {
    setLocatingPreview(true);
    try {
      const { status } = await Location.requestForegroundPermissionsAsync();
      if (status !== 'granted') return;
      const pos = await Location.getCurrentPositionAsync({
        accuracy: Location.Accuracy.Balanced,
      });
      setCurrentCoords({
        lat: pos.coords.latitude,
        lng: pos.coords.longitude,
      });
    } catch {
      // Ignore preview error if GPS is unavailable indoors
    } finally {
      setLocatingPreview(false);
    }
  }, []);

  useEffect(() => {
    const bootstrap = async () => {
      try {
        const [savedToken, rawQueue, rawSchedules, rawHistory] = await Promise.all([
          AsyncStorage.getItem(TOKEN_KEY),
          AsyncStorage.getItem(OFFLINE_QUEUE_KEY),
          AsyncStorage.getItem(CACHED_SCHEDULES_KEY),
          AsyncStorage.getItem(CACHED_HISTORY_KEY),
        ]);

        if (savedToken) setToken(savedToken);

        let parsedQueue: QueuedAttendanceItem[] = [];
        if (rawQueue) {
          const parsed = JSON.parse(rawQueue);
          if (Array.isArray(parsed)) {
            parsedQueue = parsed;
            setOfflineQueue(parsed);
          }
        }

        if (rawSchedules) {
          const cachedList = JSON.parse(rawSchedules);
          if (Array.isArray(cachedList)) {
            setSchedules(cachedList);
            const map: Record<number, boolean> = {};
            for (const s of cachedList) {
              const queuedIn = parsedQueue.some(
                (q) => q.scheduleId === s.id && q.action === 'check-in'
              );
              const queuedOut = parsedQueue.some(
                (q) => q.scheduleId === s.id && q.action === 'check-out'
              );
              map[s.id] = (Boolean(s.checked_in_today) || queuedIn) && !queuedOut;
            }
            setCheckedInMap(map);
          }
        }

        if (rawHistory) {
          const cachedHist = JSON.parse(rawHistory);
          if (Array.isArray(cachedHist)) setHistory(cachedHist);
        }
      } catch (error) {
        console.error('Failed to load local session:', error);
      } finally {
        setIsCheckingAuth(false);
      }
    };
    bootstrap();
  }, []);

  const syncOfflineQueue = useCallback(
    async (authToken: string, notifyUser = false) => {
      let currentQueue: QueuedAttendanceItem[] = [];
      try {
        const raw = await AsyncStorage.getItem(OFFLINE_QUEUE_KEY);
        if (raw) currentQueue = JSON.parse(raw);
      } catch {
        return;
      }
      if (!Array.isArray(currentQueue) || currentQueue.length === 0) return;

      setIsSyncing(true);
      const remaining: QueuedAttendanceItem[] = [];
      let syncedCount = 0;

      for (const item of currentQueue) {
        try {
          const response = await fetch(
            `http://${SERVER_IP}:8000/api/attendance/${item.action}/${item.scheduleId}/`,
            {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                Authorization: `Token ${authToken}`,
              },
              body: JSON.stringify({
                latitude: item.latitude,
                longitude: item.longitude,
                accuracy: item.accuracy,
                captured_at: item.captured_at,
                notes: item.notes,
              }),
            }
          );

          if (response.ok || response.status === 400) {
            syncedCount += response.ok ? 1 : 0;
          } else {
            remaining.push(item);
          }
        } catch {
          remaining.push(item);
        }
      }

      await saveQueue(remaining);
      setIsSyncing(false);

      if (notifyUser && syncedCount > 0) {
        Alert.alert('Offline Sync Complete', `${syncedCount} queued record(s) synced.`);
      }
    },
    []
  );

  const handleLogout = async () => {
    try {
      await AsyncStorage.multiRemove([
        TOKEN_KEY,
        CACHED_SCHEDULES_KEY,
        CACHED_HISTORY_KEY,
      ]);
    } catch (error) {
      console.error('Failed to clear local cache:', error);
    }
    setToken(null);
    setCaregiverId(FALLBACK_CAREGIVER_ID);
    setCaregiverName('Caregiver');
    setSchedules([]);
    setCheckedInMap({});
    setHistory([]);
    setIsOfflineData(false);
    setErrorMessage(null);
    setReportTarget(null);
    setPendingAction(null);
    setHistorySearch('');
    setOnlyPendingReports(false);
    setActiveTab('shift');
  };

  const handleLogin = async () => {
    setLoginLoading(true);
    try {
      const response = await fetch(`http://${SERVER_IP}:8000/api/login/`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      const data = await response.json();

      if (response.ok && data.token) {
        await AsyncStorage.setItem(TOKEN_KEY, data.token);
        setToken(data.token);
      } else {
        Alert.alert('Login Failed', 'Invalid credentials');
      }
    } catch {
      Alert.alert('Network Error', 'Could not reach the Django server.');
    } finally {
      setLoginLoading(false);
    }
  };

  const loadSchedulesForCaregiver = useCallback(
    async (authToken: string, cgId: number) => {
      setLoading(true);
      setErrorMessage(null);
      try {
        const response = await fetch(
          `http://${SERVER_IP}:8000/api/schedules/caregiver/${cgId}/`,
          {
            method: 'GET',
            headers: {
              'Content-Type': 'application/json',
              Authorization: `Token ${authToken}`,
            },
          }
        );

        if (response.status === 401) {
          await AsyncStorage.removeItem(TOKEN_KEY);
          setToken(null);
          setSchedules([]);
          Alert.alert('Session Expired', 'Please log in again.');
          return;
        }

        const data = await response.json();
        setIsOfflineData(false);

        if (Array.isArray(data)) {
          setSchedules(data);
          await AsyncStorage.setItem(CACHED_SCHEDULES_KEY, JSON.stringify(data));

          const nextMap: Record<number, boolean> = {};
          for (const item of data) {
            const hasQueuedCheckIn = offlineQueue.some(
              (q) => q.scheduleId === item.id && q.action === 'check-in'
            );
            const hasQueuedCheckOut = offlineQueue.some(
              (q) => q.scheduleId === item.id && q.action === 'check-out'
            );
            nextMap[item.id] =
              (Boolean(item.checked_in_today) || hasQueuedCheckIn) && !hasQueuedCheckOut;
          }
          setCheckedInMap(nextMap);

          if (data.length === 0) {
            setErrorMessage('No upcoming shifts found.');
          }
        }
      } catch {
        setIsOfflineData(true);
        if (schedules.length === 0) {
          setErrorMessage('Offline mode: no cached shifts available.');
        }
      } finally {
        setLoading(false);
      }
    },
    [offlineQueue, schedules.length]
  );

  const loadHistoryForCaregiver = useCallback(
    async (authToken: string, cgId: number) => {
      setHistoryLoading(true);
      try {
        const response = await fetch(
          `http://${SERVER_IP}:8000/api/attendance/history/${cgId}/`,
          {
            method: 'GET',
            headers: {
              'Content-Type': 'application/json',
              Authorization: `Token ${authToken}`,
            },
          }
        );
        if (response.ok) {
          const data = await response.json();
          setHistory(data);
          setIsOfflineData(false);
          await AsyncStorage.setItem(CACHED_HISTORY_KEY, JSON.stringify(data));
        }
      } catch {
        setIsOfflineData(true);
      } finally {
        setHistoryLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    if (!token) return;

    let active = true;
    const initCaregiverSession = async () => {
      await syncOfflineQueue(token, false);
      refreshLiveLocationPreview();

      let resolvedId = FALLBACK_CAREGIVER_ID;
      try {
        const meRes = await fetch(`http://${SERVER_IP}:8000/api/caregiver/me/`, {
          method: 'GET',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Token ${token}`,
          },
        });
        if (meRes.ok && active) {
          const meData = await meRes.json();
          if (meData.id) {
            resolvedId = meData.id;
            setCaregiverId(meData.id);
          }
          if (meData.full_name) {
            setCaregiverName(meData.full_name);
          }
        }
      } catch {
        // Keep fallback caregiver ID if offline or unlinked
      }

      if (active) {
        await loadSchedulesForCaregiver(token, resolvedId);
      }
    };

    initCaregiverSession();
    return () => {
      active = false;
    };
  }, [token, syncOfflineQueue, loadSchedulesForCaregiver, refreshLiveLocationPreview]);

  useEffect(() => {
    if (!token || activeTab !== 'history') return;
    loadHistoryForCaregiver(token, caregiverId);
  }, [token, activeTab, caregiverId, loadHistoryForCaregiver]);

  const handleRefresh = async () => {
    if (!token) return;
    setRefreshing(true);
    setNowClock(new Date());
    try {
      await syncOfflineQueue(token, true);
      if (activeTab === 'history') {
        await loadHistoryForCaregiver(token, caregiverId);
      } else {
        await Promise.all([
          loadSchedulesForCaregiver(token, caregiverId),
          refreshLiveLocationPreview(),
        ]);
      }
    } finally {
      setRefreshing(false);
    }
  };

  const handleCallPhone = async (phoneNumber?: string, label?: string) => {
    if (!phoneNumber || !phoneNumber.trim()) {
      Alert.alert('No Phone Number', `No phone number is saved for ${label || 'this contact'}.`);
      return;
    }
    const cleaned = phoneNumber.replace(/[^\d+]/g, '');
    const telUrl = `tel:${cleaned}`;
    try {
      const supported = await Linking.canOpenURL(telUrl);
      if (supported) {
        await Linking.openURL(telUrl);
      } else {
        Alert.alert('Dialer Unavailable', `Please call ${phoneNumber} manually.`);
      }
    } catch {
      Alert.alert('Call Failed', `Unable to open phone dialer for ${phoneNumber}.`);
    }
  };

  const promptAttendanceAction = (
    action: 'check-in' | 'check-out',
    targetSchedule: ScheduleData
  ) => {
    setShiftNoteInput('');
    setPendingAction({ action, schedule: targetSchedule });
  };

  const executeAttendanceAction = async () => {
    if (!pendingAction || !token) return;
    const { action, schedule } = pendingAction;
    const customNote =
      shiftNoteInput.trim() ||
      (action === 'check-in'
        ? 'Checked in via mobile app.'
        : 'Checked out via mobile app.');

    setPendingAction(null);
    setActiveActionScheduleId(schedule.id);

    let lat: number | null = null;
    let lng: number | null = null;
    let acc: number | null = null;
    const capturedAt = new Date().toISOString();

    try {
      const { status } = await Location.requestForegroundPermissionsAsync();
      if (status !== 'granted') {
        Alert.alert(
          'Permission Denied',
          `Location permission is required to ${action}.`
        );
        return;
      }

      const location = await Location.getCurrentPositionAsync({
        accuracy: Location.Accuracy.High,
      });
      lat = location.coords.latitude;
      lng = location.coords.longitude;
      acc = location.coords.accuracy ?? null;
      setCurrentCoords({ lat, lng });

      const response = await fetch(
        `http://${SERVER_IP}:8000/api/attendance/${action}/${schedule.id}/`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Token ${token}`,
          },
          body: JSON.stringify({
            latitude: lat,
            longitude: lng,
            accuracy: acc,
            captured_at: capturedAt,
            notes: customNote,
          }),
        }
      );

      const data = await response.json();
      if (response.ok) {
        if (action === 'check-in') {
          setCheckedInMap((prev) => ({ ...prev, [schedule.id]: true }));
          const vStatus = data.verification_status || 'Recorded';
          const distInfo =
            data.distance_m !== null && data.distance_m !== undefined
              ? ` (${data.distance_m}m from residence)`
              : '';
          const accInfo =
            data.accuracy_m !== null && data.accuracy_m !== undefined
              ? `\nGPS Accuracy: ±${data.accuracy_m}m`
              : '';

          Alert.alert(
            `Check-In: ${vStatus}`,
            `GPS location recorded${distInfo}.${accInfo}`
          );
        } else {
          setCheckedInMap((prev) => ({ ...prev, [schedule.id]: false }));
          Alert.alert('Shift Completed', 'Your final GPS location was verified.');
          const todayStr = new Date().toISOString().split('T')[0];
          if (!schedule.end_date || todayStr >= schedule.end_date) {
            setSchedules((prev) => prev.filter((s) => s.id !== schedule.id));
          }
        }
      } else {
        Alert.alert(
          action === 'check-in' ? 'Check-in Rejected' : 'Check-out Rejected',
          data.error || 'Unknown error.'
        );
      }
    } catch {
      if (lat !== null && lng !== null) {
        const queuedItem: QueuedAttendanceItem = {
          id: `${Date.now()}_${action === 'check-in' ? 'in' : 'out'}`,
          action,
          scheduleId: schedule.id,
          latitude: lat,
          longitude: lng,
          accuracy: acc,
          captured_at: capturedAt,
          notes: `${customNote} (Offline)`,
        };
        await saveQueue([...offlineQueue, queuedItem]);
        setCheckedInMap((prev) => ({
          ...prev,
          [schedule.id]: action === 'check-in',
        }));
        Alert.alert(
          'Saved Offline',
          'No connection. Your GPS coordinates, note, and timestamp are queued and will sync automatically when online.'
        );
      } else {
        Alert.alert('GPS Error', 'Could not obtain GPS fix.');
      }
    } finally {
      setActiveActionScheduleId(null);
    }
  };

  const openReportModal = (item: HistoryItem) => {
    setReportTarget(item);
    setClientCondition('Good');
    setTasksCompleted('');
    setCaregiverNotes('');
    setIssuesReported(false);
  };

  const handleSubmitCareReport = async () => {
    if (!reportTarget || !token) return;
    if (!tasksCompleted.trim()) {
      Alert.alert('Required', 'Please describe the tasks completed.');
      return;
    }

    setSubmittingReport(true);
    try {
      const response = await fetch(
        `http://${SERVER_IP}:8000/api/care-reports/create/${reportTarget.id}/`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Token ${token}`,
          },
          body: JSON.stringify({
            client_condition: clientCondition,
            tasks_completed: tasksCompleted.trim(),
            caregiver_notes: caregiverNotes.trim(),
            issues_reported: issuesReported,
          }),
        }
      );

      const data = await response.json();
      if (response.ok) {
        Alert.alert('Care Report Saved', 'Your care report has been submitted.');
        setReportTarget(null);
        await loadHistoryForCaregiver(token, caregiverId);
      } else {
        Alert.alert('Submission Failed', data.error || 'Could not submit report.');
      }
    } catch {
      Alert.alert('Network Error', 'Could not reach the server to submit report.');
    } finally {
      setSubmittingReport(false);
    }
  };

  if (isCheckingAuth) {
    return (
      <View style={styles.container}>
        <ActivityIndicator size="large" color="#1a5276" />
        <Text style={styles.subtitle}>Loading session...</Text>
      </View>
    );
  }

  if (!token) {
    return (
      <View style={styles.container}>
        <Text style={styles.title}>Health First</Text>
        <Text style={styles.subtitle}>Caregiver Login</Text>
        <View style={styles.card}>
          <TextInput
            style={styles.input}
            placeholder="Username"
            value={username}
            onChangeText={setUsername}
            autoCapitalize="none"
          />
          <TextInput
            style={styles.input}
            placeholder="Password"
            value={password}
            onChangeText={setPassword}
            secureTextEntry
          />
          <TouchableOpacity style={styles.loginBtn} onPress={handleLogin} disabled={loginLoading}>
            {loginLoading ? (
              <ActivityIndicator color="#fff" />
            ) : (
              <Text style={styles.btnText}>Secure Login</Text>
            )}
          </TouchableOpacity>
        </View>
      </View>
    );
  }

  const todayStr = nowClock.toISOString().split('T')[0];

  const renderGeofencePreview = (client: Client) => {
    const targetLat =
      client.residence_lat !== null && client.residence_lat !== undefined
        ? Number(client.residence_lat)
        : null;
    const targetLng =
      client.residence_lng !== null && client.residence_lng !== undefined
        ? Number(client.residence_lng)
        : null;
    const radius = client.geofence_radius_m || 150;

    if (
      targetLat === null ||
      targetLng === null ||
      Number.isNaN(targetLat) ||
      Number.isNaN(targetLng)
    ) {
      return (
        <View style={styles.geoBoxNeutral}>
          <Ionicons name="location-outline" size={15} color="#566573" />
          <Text style={styles.geoTextNeutral}>
            Residence coordinates not configured yet
          </Text>
        </View>
      );
    }

    if (!currentCoords) {
      return (
        <TouchableOpacity
          style={styles.geoBoxNeutral}
          onPress={refreshLiveLocationPreview}
          disabled={locatingPreview}
        >
          <Ionicons name="navigate-outline" size={15} color="#1a5276" />
          <Text style={styles.geoTextNeutral}>
            {locatingPreview
              ? 'Checking GPS distance to residence...'
              : `Tap to preview distance (Geofence: ${radius}m)`}
          </Text>
        </TouchableOpacity>
      );
    }

    const distance = calculateDistanceMeters(
      currentCoords.lat,
      currentCoords.lng,
      targetLat,
      targetLng
    );
    const inside = distance <= radius;

    return (
      <TouchableOpacity
        style={[styles.geoBox, inside ? styles.geoBoxInside : styles.geoBoxOutside]}
        onPress={refreshLiveLocationPreview}
        disabled={locatingPreview}
      >
        <Ionicons
          name={inside ? 'checkmark-circle' : 'alert-circle'}
          size={16}
          color={inside ? '#1e8449' : '#922b21'}
        />
        <Text style={[styles.geoText, inside ? styles.geoTextInside : styles.geoTextOutside]}>
          {inside
            ? `Inside Geofence (${distance}m / ${radius}m max)`
            : `Outside Geofence (${distance}m away · ${radius}m max)`}
        </Text>
      </TouchableOpacity>
    );
  };

  const pendingReportCount = history.filter(
    (h) => Boolean(h.check_out_time) && !h.has_care_report
  ).length;

  const filteredHistory = history.filter((item) => {
    if (onlyPendingReports && (!item.check_out_time || item.has_care_report)) {
      return false;
    }
    if (historySearch.trim()) {
      const q = historySearch.trim().toLowerCase();
      const matchesClient = item.client_name.toLowerCase().includes(q);
      const matchesDate = item.date.toLowerCase().includes(q);
      const matchesType = item.shift_type.toLowerCase().includes(q);
      return matchesClient || matchesDate || matchesType;
    }
    return true;
  });

  const renderTabContent = () => {
    if (activeTab === 'shift') {
      return (
        <View style={{ width: '100%' }}>
          {isOfflineData && (
            <View style={styles.cacheBanner}>
              <Ionicons name="cloud-offline-outline" size={16} color="#566573" />
              <Text style={styles.cacheBannerText}>
                Viewing cached shifts (offline mode)
              </Text>
            </View>
          )}

          {offlineQueue.length > 0 && (
            <View style={styles.offlineBanner}>
              <Text style={styles.offlineBannerText}>
                {offlineQueue.length} offline record(s) waiting to sync
              </Text>
              <TouchableOpacity
                style={styles.syncNowBtn}
                onPress={() => token && syncOfflineQueue(token, true)}
                disabled={isSyncing}
              >
                <Text style={styles.syncNowText}>
                  {isSyncing ? 'Syncing...' : 'Sync Now'}
                </Text>
              </TouchableOpacity>
            </View>
          )}

          {loading && schedules.length === 0 ? (
            <ActivityIndicator size="large" color="#1a5276" style={{ marginTop: 50 }} />
          ) : schedules.length === 0 ? (
            <Text style={styles.errorText}>
              {errorMessage || 'No upcoming shifts found.'}
            </Text>
          ) : (
            schedules.map((item, idx) => {
              const client = item.assignment.client;
              const isLiveIn = item.shift_type === 'Live-in';
              const isFinalDay = !!item.end_date && todayStr >= item.end_date;
              const showCheckOut = !isLiveIn || (isLiveIn && isFinalDay);
              const isCheckedIn = Boolean(checkedInMap[item.id]);
              const isBusy = activeActionScheduleId === item.id;
              const windowStatus = getShiftWindowStatus(item, nowClock);

              return (
                <View key={item.id} style={[styles.card, idx > 0 && { marginTop: 16 }]}>
                  <View style={styles.badgeRow}>
                    <Text style={styles.shiftHeader}>
                      {schedules.length > 1
                        ? `Shift #${item.id} (${idx + 1}/${schedules.length})`
                        : `Active Shift #${item.id}`}
                    </Text>
                    <View
                      style={[
                        styles.badge,
                        isLiveIn ? styles.liveInBadge : styles.liveOutBadge,
                      ]}
                    >
                      <Text style={styles.badgeText}>{item.shift_type}</Text>
                    </View>
                  </View>

                  {/* Live Shift Window / Countdown Pill */}
                  <View
                    style={[
                      styles.windowPill,
                      windowStatus.tone === 'active' && styles.windowPillActive,
                      windowStatus.tone === 'ending' && styles.windowPillEnding,
                      windowStatus.tone === 'upcoming' && styles.windowPillUpcoming,
                      windowStatus.tone === 'ended' && styles.windowPillEnded,
                    ]}
                  >
                    <Ionicons
                      name={
                        windowStatus.tone === 'active'
                          ? 'radio-button-on'
                          : windowStatus.tone === 'ending'
                          ? 'alarm-outline'
                          : 'time-outline'
                      }
                      size={14}
                      color={
                        windowStatus.tone === 'active'
                          ? '#1e8449'
                          : windowStatus.tone === 'ending'
                          ? '#b9770e'
                          : windowStatus.tone === 'upcoming'
                          ? '#1a5276'
                          : '#566573'
                      }
                    />
                    <Text
                      style={[
                        styles.windowPillText,
                        windowStatus.tone === 'active' && { color: '#1e8449' },
                        windowStatus.tone === 'ending' && { color: '#b9770e' },
                        windowStatus.tone === 'upcoming' && { color: '#1a5276' },
                        windowStatus.tone === 'ended' && { color: '#566573' },
                      ]}
                    >
                      {windowStatus.label}
                    </Text>
                  </View>

                  <Text style={styles.info}>Client: {client.full_name}</Text>
                  {!!client.residential_address && (
                    <Text style={styles.addressText}>
                      Address: {client.residential_address}
                    </Text>
                  )}
                  <Text style={styles.info}>
                    Block: {item.start_date} to {item.end_date}
                  </Text>
                  <Text style={styles.info}>
                    Daily Hours: {item.daily_start_time.slice(0, 5)} -{' '}
                    {item.daily_end_time.slice(0, 5)}
                  </Text>

                  {/* Emergency Contact Quick Dial */}
                  {(client.emergency_contact_name || client.emergency_contact_phone) && (
                    <View style={styles.emergencyRow}>
                      <View style={{ flex: 1, marginRight: 8 }}>
                        <Text style={styles.emergencyLabel}>Emergency Contact</Text>
                        <Text style={styles.emergencyValue}>
                          {client.emergency_contact_name || 'On-file Contact'}
                          {client.emergency_contact_phone
                            ? ` · ${client.emergency_contact_phone}`
                            : ''}
                        </Text>
                      </View>
                      {!!client.emergency_contact_phone && (
                        <TouchableOpacity
                          style={styles.callBtn}
                          onPress={() =>
                            handleCallPhone(
                              client.emergency_contact_phone,
                              client.emergency_contact_name || client.full_name
                            )
                          }
                        >
                          <Ionicons name="call" size={15} color="#fff" />
                          <Text style={styles.callBtnText}>Call</Text>
                        </TouchableOpacity>
                      )}
                    </View>
                  )}

                  {renderGeofencePreview(client)}

                  <View style={styles.actionRow}>
                    <TouchableOpacity
                      style={[
                        styles.checkInBtn,
                        !showCheckOut && { flex: 1 },
                        isCheckedIn && { opacity: 0.5 },
                      ]}
                      onPress={() => promptAttendanceAction('check-in', item)}
                      disabled={isBusy || isCheckedIn}
                    >
                      {isBusy && !isCheckedIn ? (
                        <ActivityIndicator color="#fff" />
                      ) : (
                        <Text style={styles.btnText} numberOfLines={1}>
                          {isCheckedIn ? '✅ Checked In' : '📍 Check In'}
                        </Text>
                      )}
                    </TouchableOpacity>

                    {showCheckOut && (
                      <TouchableOpacity
                        style={[styles.checkOutBtn, !isCheckedIn && { opacity: 0.65 }]}
                        onPress={() => promptAttendanceAction('check-out', item)}
                        disabled={isBusy}
                      >
                        {isBusy && isCheckedIn ? (
                          <ActivityIndicator color="#fff" />
                        ) : (
                          <Text style={styles.btnText} numberOfLines={1}>
                            🏁 Check Out
                          </Text>
                        )}
                      </TouchableOpacity>
                    )}
                  </View>
                </View>
              );
            })
          )}
        </View>
      );
    }

    if (activeTab === 'history') {
      return (
        <View style={{ width: '100%' }}>
          {isOfflineData && (
            <View style={styles.cacheBanner}>
              <Ionicons name="cloud-offline-outline" size={16} color="#566573" />
              <Text style={styles.cacheBannerText}>
                Viewing cached attendance history (offline mode)
              </Text>
            </View>
          )}

          <Text style={styles.sectionTitle}>Recent Attendance</Text>

          {/* Search & Care Report Filter Bar */}
          <View style={styles.filterContainer}>
            <View style={styles.searchInputRow}>
              <Ionicons name="search-outline" size={18} color="#7f8c8d" />
              <TextInput
                style={styles.searchInput}
                placeholder="Search client, date (YYYY-MM-DD), or type..."
                value={historySearch}
                onChangeText={setHistorySearch}
                autoCapitalize="none"
              />
              {historySearch.length > 0 && (
                <TouchableOpacity onPress={() => setHistorySearch('')}>
                  <Ionicons name="close-circle" size={18} color="#7f8c8d" />
                </TouchableOpacity>
              )}
            </View>

            <View style={styles.filterChipsRow}>
              <TouchableOpacity
                style={[
                  styles.filterChip,
                  !onlyPendingReports && styles.filterChipActive,
                ]}
                onPress={() => setOnlyPendingReports(false)}
              >
                <Text
                  style={[
                    styles.filterChipText,
                    !onlyPendingReports && styles.filterChipTextActive,
                  ]}
                >
                  All Logs ({history.length})
                </Text>
              </TouchableOpacity>

              <TouchableOpacity
                style={[
                  styles.filterChip,
                  onlyPendingReports && styles.filterChipActive,
                ]}
                onPress={() => setOnlyPendingReports(true)}
              >
                <Text
                  style={[
                    styles.filterChipText,
                    onlyPendingReports && styles.filterChipTextActive,
                  ]}
                >
                  Needs Care Report ({pendingReportCount})
                </Text>
              </TouchableOpacity>
            </View>
          </View>

          {historyLoading && history.length === 0 ? (
            <ActivityIndicator size="large" color="#1a5276" style={{ marginTop: 30 }} />
          ) : filteredHistory.length === 0 ? (
            <Text style={styles.emptyText}>
              {history.length === 0
                ? 'No attendance records yet.'
                : 'No logs match your current filter.'}
            </Text>
          ) : (
            filteredHistory.map((item) => (
              <View key={item.id} style={styles.historyCard}>
                <View style={styles.badgeRow}>
                  <Text style={styles.historyDate}>{item.date}</Text>
                  <Text style={styles.historyType}>{item.shift_type}</Text>
                </View>
                <Text style={styles.info}>Client: {item.client_name}</Text>
                <Text style={styles.timeText}>
                  In: {item.check_in_time || '—'} | Out: {item.check_out_time || '—'}
                </Text>

                {item.check_out_time && !item.has_care_report && (
                  <TouchableOpacity
                    style={styles.reportBtn}
                    onPress={() => openReportModal(item)}
                  >
                    <Text style={styles.reportBtnText}>📝 Write Care Report</Text>
                  </TouchableOpacity>
                )}
                {item.has_care_report && (
                  <Text style={styles.reportDoneText}>✓ Care report submitted</Text>
                )}
              </View>
            ))
          )}
        </View>
      );
    }

    return (
      <View style={styles.card}>
        <Text style={styles.shiftHeader}>Caregiver Profile</Text>
        <Text style={styles.info}>Name: {caregiverName}</Text>
        <Text style={styles.info}>Username: {username}</Text>
        <Text style={styles.info}>Caregiver ID: #{caregiverId}</Text>
        <Text style={styles.info}>Active Shifts: {schedules.length}</Text>
        <Text style={styles.info}>Pending Care Reports: {pendingReportCount}</Text>
        <Text style={styles.info}>Agency: Health First Consult</Text>

        <TouchableOpacity style={styles.logoutBtn} onPress={handleLogout}>
          <Text style={styles.btnText}>Log Out</Text>
        </TouchableOpacity>
      </View>
    );
  };

  return (
    <View style={styles.mainWrapper}>
      <View style={styles.topHeader}>
        <Text style={styles.title}>Health First</Text>
      </View>

      <ScrollView
        contentContainerStyle={styles.scrollContainer}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={handleRefresh}
            colors={['#1a5276']}
          />
        }
      >
        {renderTabContent()}
      </ScrollView>

      {/* Optional Shift Notes Confirmation Modal */}
      <Modal
        visible={!!pendingAction}
        animationType="fade"
        transparent
        onRequestClose={() => setPendingAction(null)}
      >
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <Text style={styles.shiftHeader}>
              {pendingAction?.action === 'check-in'
                ? 'Confirm GPS Check-In'
                : 'Confirm GPS Check-Out'}
            </Text>
            {pendingAction && (
              <Text style={styles.modalSubtitle}>
                {pendingAction.schedule.assignment.client.full_name} ·{' '}
                {pendingAction.schedule.shift_type}
              </Text>
            )}

            <Text style={styles.fieldLabel}>Shift Note (Optional)</Text>
            <TextInput
              style={[styles.input, styles.multilineInput]}
              placeholder={
                pendingAction?.action === 'check-in'
                  ? 'e.g., Arrived at residence, client resting...'
                  : 'e.g., Shift completed smoothly, handed over to family...'
              }
              value={shiftNoteInput}
              onChangeText={setShiftNoteInput}
              multiline
            />

            <View style={styles.actionRow}>
              <TouchableOpacity
                style={styles.cancelBtn}
                onPress={() => setPendingAction(null)}
              >
                <Text style={styles.btnText}>Cancel</Text>
              </TouchableOpacity>
              <TouchableOpacity
                style={
                  pendingAction?.action === 'check-in'
                    ? styles.checkInBtn
                    : styles.checkOutBtn
                }
                onPress={executeAttendanceAction}
              >
                <Text style={styles.btnText}>
                  {pendingAction?.action === 'check-in'
                    ? 'Confirm Check-In'
                    : 'Confirm Check-Out'}
                </Text>
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>

      {/* Care Report Modal */}
      <Modal
        visible={!!reportTarget}
        animationType="slide"
        transparent
        onRequestClose={() => setReportTarget(null)}
      >
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <Text style={styles.shiftHeader}>Care Report</Text>
            {reportTarget && (
              <Text style={styles.modalSubtitle}>
                {reportTarget.client_name} · {reportTarget.date}
              </Text>
            )}

            <Text style={styles.fieldLabel}>Client Condition</Text>
            <View style={styles.conditionRow}>
              {CONDITION_OPTIONS.map((opt) => (
                <TouchableOpacity
                  key={opt}
                  style={[
                    styles.conditionChip,
                    clientCondition === opt && styles.conditionChipActive,
                  ]}
                  onPress={() => setClientCondition(opt)}
                >
                  <Text
                    style={[
                      styles.conditionChipText,
                      clientCondition === opt && styles.conditionChipTextActive,
                    ]}
                  >
                    {opt}
                  </Text>
                </TouchableOpacity>
              ))}
            </View>

            <Text style={styles.fieldLabel}>Tasks Completed *</Text>
            <TextInput
              style={[styles.input, styles.multilineInput]}
              placeholder="Meals, vitals, hygiene, mobility support..."
              value={tasksCompleted}
              onChangeText={setTasksCompleted}
              multiline
            />

            <Text style={styles.fieldLabel}>Caregiver Notes</Text>
            <TextInput
              style={[styles.input, styles.multilineInput]}
              placeholder="Additional observations..."
              value={caregiverNotes}
              onChangeText={setCaregiverNotes}
              multiline
            />

            <View style={styles.switchRow}>
              <Text style={styles.fieldLabel}>Issues or concerns reported?</Text>
              <Switch value={issuesReported} onValueChange={setIssuesReported} />
            </View>

            <View style={styles.actionRow}>
              <TouchableOpacity
                style={styles.cancelBtn}
                onPress={() => setReportTarget(null)}
                disabled={submittingReport}
              >
                <Text style={styles.btnText}>Cancel</Text>
              </TouchableOpacity>
              <TouchableOpacity
                style={styles.submitBtn}
                onPress={handleSubmitCareReport}
                disabled={submittingReport}
              >
                {submittingReport ? (
                  <ActivityIndicator color="#fff" />
                ) : (
                  <Text style={styles.btnText}>Submit Report</Text>
                )}
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>

      <View style={styles.tabBar}>
        <TouchableOpacity style={styles.tabItem} onPress={() => setActiveTab('shift')}>
          <Ionicons
            name={activeTab === 'shift' ? 'calendar' : 'calendar-outline'}
            size={24}
            color={activeTab === 'shift' ? '#1a5276' : '#7f8c8d'}
          />
          <Text style={[styles.tabLabel, activeTab === 'shift' && styles.tabLabelActive]}>
            Shift
          </Text>
        </TouchableOpacity>

        <TouchableOpacity style={styles.tabItem} onPress={() => setActiveTab('history')}>
          <Ionicons
            name={activeTab === 'history' ? 'time' : 'time-outline'}
            size={24}
            color={activeTab === 'history' ? '#1a5276' : '#7f8c8d'}
          />
          <Text style={[styles.tabLabel, activeTab === 'history' && styles.tabLabelActive]}>
            History
          </Text>
        </TouchableOpacity>

        <TouchableOpacity style={styles.tabItem} onPress={() => setActiveTab('profile')}>
          <Ionicons
            name={activeTab === 'profile' ? 'person' : 'person-outline'}
            size={24}
            color={activeTab === 'profile' ? '#1a5276' : '#7f8c8d'}
          />
          <Text style={[styles.tabLabel, activeTab === 'profile' && styles.tabLabelActive]}>
            Profile
          </Text>
        </TouchableOpacity>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  mainWrapper: { flex: 1, backgroundColor: '#f5f5f5' },
  topHeader: {
    paddingTop: 50,
    paddingBottom: 15,
    paddingHorizontal: 20,
    backgroundColor: '#fff',
    borderBottomWidth: 1,
    borderBottomColor: '#e0e0e0',
  },
  scrollContainer: { flexGrow: 1, alignItems: 'center', padding: 20 },
  container: {
    flex: 1,
    backgroundColor: '#f5f5f5',
    alignItems: 'center',
    justifyContent: 'center',
    padding: 20,
  },
  title: { fontSize: 26, fontWeight: 'bold', color: '#1a5276' },
  subtitle: { fontSize: 18, color: '#666', marginBottom: 20, marginTop: 10 },
  sectionTitle: { fontSize: 20, fontWeight: 'bold', color: '#2c3e50', marginBottom: 12 },
  cacheBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    backgroundColor: '#eaecee',
    borderRadius: 8,
    paddingVertical: 8,
    paddingHorizontal: 12,
    marginBottom: 12,
  },
  cacheBannerText: { color: '#566573', fontSize: 12, fontWeight: '600' },
  offlineBanner: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    backgroundColor: '#fcf3cf',
    borderColor: '#f1c40f',
    borderWidth: 1,
    borderRadius: 8,
    padding: 12,
    marginBottom: 14,
  },
  offlineBannerText: {
    color: '#7d6608',
    fontSize: 13,
    fontWeight: '600',
    flex: 1,
    marginRight: 8,
  },
  syncNowBtn: {
    backgroundColor: '#1a5276',
    paddingVertical: 6,
    paddingHorizontal: 12,
    borderRadius: 6,
  },
  syncNowText: { color: '#fff', fontSize: 12, fontWeight: 'bold' },
  card: {
    backgroundColor: '#fff',
    padding: 20,
    borderRadius: 10,
    width: '100%',
    elevation: 3,
  },
  windowPill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    alignSelf: 'flex-start',
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 12,
    marginBottom: 10,
  },
  windowPillActive: { backgroundColor: '#d4efdf' },
  windowPillEnding: { backgroundColor: '#fcf3cf' },
  windowPillUpcoming: { backgroundColor: '#d6eaf8' },
  windowPillEnded: { backgroundColor: '#eaecee' },
  windowPillText: { fontSize: 12, fontWeight: '700' },
  emergencyRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    backgroundColor: '#f8f9f9',
    borderWidth: 1,
    borderColor: '#e5e7e9',
    borderRadius: 8,
    paddingVertical: 8,
    paddingHorizontal: 10,
    marginTop: 8,
  },
  emergencyLabel: {
    fontSize: 11,
    fontWeight: '700',
    color: '#7f8c8d',
    textTransform: 'uppercase',
  },
  emergencyValue: { fontSize: 13, fontWeight: '600', color: '#2c3e50', marginTop: 2 },
  callBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    backgroundColor: '#1a5276',
    paddingVertical: 7,
    paddingHorizontal: 12,
    borderRadius: 6,
  },
  callBtnText: { color: '#fff', fontSize: 12, fontWeight: 'bold' },
  filterContainer: { marginBottom: 14 },
  searchInputRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    backgroundColor: '#fff',
    borderWidth: 1,
    borderColor: '#d5d8dc',
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 8,
    marginBottom: 10,
  },
  searchInput: { flex: 1, fontSize: 14, color: '#2c3e50', paddingVertical: 2 },
  filterChipsRow: { flexDirection: 'row', gap: 8 },
  filterChip: {
    paddingVertical: 6,
    paddingHorizontal: 12,
    borderRadius: 16,
    backgroundColor: '#fff',
    borderWidth: 1,
    borderColor: '#d5d8dc',
  },
  filterChipActive: { backgroundColor: '#1a5276', borderColor: '#1a5276' },
  filterChipText: { fontSize: 12, fontWeight: '600', color: '#2c3e50' },
  filterChipTextActive: { color: '#fff' },
  historyCard: {
    backgroundColor: '#fff',
    padding: 15,
    borderRadius: 10,
    width: '100%',
    elevation: 2,
    marginBottom: 12,
  },
  historyDate: { fontSize: 16, fontWeight: 'bold', color: '#1a5276' },
  historyType: { fontSize: 13, fontWeight: '600', color: '#7f8c8d' },
  timeText: { fontSize: 14, color: '#27ae60', marginTop: 6, fontWeight: '600' },
  reportBtn: {
    backgroundColor: '#1a5276',
    paddingVertical: 8,
    paddingHorizontal: 12,
    borderRadius: 6,
    marginTop: 10,
    alignSelf: 'flex-start',
  },
  reportBtnText: { color: '#fff', fontSize: 13, fontWeight: 'bold' },
  reportDoneText: { color: '#27ae60', fontSize: 12, fontWeight: '600', marginTop: 8 },
  badgeRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 8,
  },
  badge: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 12 },
  liveInBadge: { backgroundColor: '#d4efdf' },
  liveOutBadge: { backgroundColor: '#d6eaf8' },
  badgeText: { fontSize: 12, fontWeight: 'bold', color: '#1a5276' },
  geoBox: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingVertical: 8,
    paddingHorizontal: 10,
    borderRadius: 8,
    marginTop: 8,
  },
  geoBoxInside: { backgroundColor: '#d4efdf' },
  geoBoxOutside: { backgroundColor: '#fadbd8' },
  geoBoxNeutral: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingVertical: 8,
    paddingHorizontal: 10,
    borderRadius: 8,
    marginTop: 8,
    backgroundColor: '#f2f4f4',
  },
  geoText: { fontSize: 12, fontWeight: '700', flex: 1 },
  geoTextInside: { color: '#1e8449' },
  geoTextOutside: { color: '#922b21' },
  geoTextNeutral: { fontSize: 12, color: '#566573', fontWeight: '600', flex: 1 },
  input: {
    borderWidth: 1,
    borderColor: '#ccc',
    borderRadius: 8,
    padding: 12,
    marginBottom: 12,
    fontSize: 15,
    backgroundColor: '#fff',
  },
  multilineInput: { minHeight: 70, textAlignVertical: 'top' },
  loginBtn: { backgroundColor: '#1a5276', padding: 15, borderRadius: 8, alignItems: 'center' },
  logoutBtn: {
    backgroundColor: '#e74c3c',
    padding: 15,
    borderRadius: 8,
    alignItems: 'center',
    marginTop: 20,
  },
  actionRow: { flexDirection: 'row', gap: 10, marginTop: 16 },
  checkInBtn: {
    backgroundColor: '#27ae60',
    paddingVertical: 14,
    paddingHorizontal: 12,
    borderRadius: 8,
    alignItems: 'center',
    flex: 1,
  },
  checkOutBtn: {
    backgroundColor: '#e74c3c',
    paddingVertical: 14,
    paddingHorizontal: 12,
    borderRadius: 8,
    alignItems: 'center',
    flex: 1,
  },
  cancelBtn: {
    backgroundColor: '#7f8c8d',
    paddingVertical: 13,
    borderRadius: 8,
    alignItems: 'center',
    flex: 1,
  },
  submitBtn: {
    backgroundColor: '#27ae60',
    paddingVertical: 13,
    borderRadius: 8,
    alignItems: 'center',
    flex: 1,
  },
  btnText: { color: '#fff', fontSize: 15, fontWeight: 'bold' },
  shiftHeader: { fontSize: 20, fontWeight: 'bold', color: '#2c3e50' },
  modalSubtitle: { fontSize: 14, color: '#666', marginBottom: 12, marginTop: 2 },
  fieldLabel: { fontSize: 14, fontWeight: '600', color: '#2c3e50', marginBottom: 6 },
  conditionRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginBottom: 12 },
  conditionChip: {
    paddingVertical: 6,
    paddingHorizontal: 10,
    borderRadius: 16,
    borderWidth: 1,
    borderColor: '#ccc',
  },
  conditionChipActive: { backgroundColor: '#1a5276', borderColor: '#1a5276' },
  conditionChipText: { fontSize: 12, color: '#333', fontWeight: '600' },
  conditionChipTextActive: { color: '#fff' },
  switchRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 8,
  },
  modalBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.45)',
    justifyContent: 'center',
    padding: 18,
  },
  modalCard: { backgroundColor: '#fff', borderRadius: 12, padding: 20, elevation: 6 },
  info: { fontSize: 16, marginBottom: 5, color: '#333' },
  addressText: { fontSize: 14, marginBottom: 5, color: '#555' },
  errorText: {
    color: '#c62828',
    fontSize: 16,
    fontWeight: 'bold',
    textAlign: 'center',
    marginTop: 20,
  },
  emptyText: { color: '#7f8c8d', fontSize: 16, textAlign: 'center', marginTop: 30 },
  tabBar: {
    flexDirection: 'row',
    backgroundColor: '#fff',
    borderTopWidth: 1,
    borderTopColor: '#e0e0e0',
    paddingVertical: 10,
    paddingBottom: 18,
  },
  tabItem: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  tabLabel: { fontSize: 12, color: '#7f8c8d', marginTop: 4 },
  tabLabelActive: { color: '#1a5276', fontWeight: 'bold' },
});