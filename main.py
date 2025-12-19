from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import List, Optional
import random
import json
import os
import uuid
import io
import csv

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], 
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Data Models ---
class EventCreate(BaseModel):
    title: str
    start_date: str 
    end_date: str   
    location: str
    rounds: int

class EventInfoUpdate(BaseModel):
    title: str
    start_date: str 
    end_date: str   
    location: str
    details: str
    rounds: int

class PlayerInput(BaseModel):
    name: str
    army: str   

class MatchResult(BaseModel):
    player1_name: str
    player1_score: int
    player2_name: str
    player2_score: int

class PlayerStatusUpdate(BaseModel):
    name: str
    action: str 

# --- GLOBAL DATABASE ---
events_db = {}
DATA_FILE = "events_data.json"

# --- HELPER: SAVE & LOAD ---
def save_db():
    try:
        with open(DATA_FILE, "w") as f:
            json.dump(events_db, f, indent=4)
    except Exception as e:
        print(f"Error saving data: {e}")

def load_db():
    global events_db
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r") as f:
                events_db = json.load(f)
        except Exception as e:
            print(f"Error loading data: {e}")

load_db()

def get_event(event_id: str):
    if event_id not in events_db:
        raise HTTPException(status_code=404, detail="Event not found")
    return events_db[event_id]

def has_played(match_history, p1_name, p2_name):
    for match in match_history:
        if (match["player1"] == p1_name and match["player2"] == p2_name) or \
           (match["player1"] == p2_name and match["player2"] == p1_name):
            return True
    return False

# --- DIRECTORY ROUTES ---

@app.get("/events")
def get_all_events():
    summary = []
    for eid, data in events_db.items():
        summary.append({
            "id": eid,
            "title": data["event_info"]["title"],
            "start_date": data["event_info"]["start_date"],
            "location": data["event_info"]["location"],
            "player_count": len(data["players"]),
            "rounds": data["event_info"]["rounds"]
        })
    return summary

@app.post("/events/create")
def create_event(evt: EventCreate):
    new_id = str(uuid.uuid4())
    events_db[new_id] = {
        "players": [],
        "match_history": [],
        "pairings": [],
        "round": 0,
        "open_matches": 0,
        "event_info": {
            "title": evt.title,
            "start_date": evt.start_date,
            "end_date": evt.end_date,
            "location": evt.location,
            "details": "2000 Points, Matched Play.",
            "rounds": evt.rounds
        }
    }
    save_db()
    return {"id": new_id, "message": "Event created"}

# --- EVENT SPECIFIC ROUTES ---

@app.get("/events/{event_id}/info")
def get_event_info(event_id: str):
    return get_event(event_id)["event_info"]

@app.post("/events/{event_id}/update")
def update_event_info(event_id: str, info: EventInfoUpdate):
    evt = get_event(event_id)
    evt["event_info"] = info.dict()
    save_db()
    return {"message": "Updated"}

@app.get("/events/{event_id}/round")
def get_round_info(event_id: str):
    return {"round": get_event(event_id)["round"]}

@app.get("/events/{event_id}/players")
def get_players(event_id: str):
    evt = get_event(event_id)
    
    # --- PASS 1: Calculate Raw Stats (Wins, VP, Games Played) ---
    stats = {}
    for p in evt["players"]:
        stats[p["name"]] = {
            "name": p["name"],
            "army": p["army"],
            "dropped": p.get("dropped", False),
            "flagged": p.get("flagged", False),
            "checked_in": p.get("checked_in", False),
            "wins": 0,
            "draws": 0,
            "losses": 0,
            "total_vp": 0,
            "vp_diff": 0,
            "games_played": 0,
            "opponents": [], 
            "history": [],
            "first_loss_round": 999
        }

    for m in evt["match_history"]:
        p1, p2 = m["player1"], m["player2"]
        s1, s2 = m["score1"], m["score2"]
        r = m.get("round", 1)

        # Helper to update a single player's stats
        def update_p(name, score, opp_score, opp_name, round_num):
            if name not in stats: return
            p = stats[name]
            p["total_vp"] += score
            p["vp_diff"] += (score - opp_score)
            p["games_played"] += 1
            if opp_name != "BYE": p["opponents"].append(opp_name)
            
            res = "D"
            if score > opp_score: 
                p["wins"] += 1; res = "W"
            elif score < opp_score: 
                p["losses"] += 1; res = "L"
                if round_num < p["first_loss_round"]: p["first_loss_round"] = round_num
            else: p["draws"] += 1
            
            p["history"].append({"score": score, "result": res, "round": round_num})

        update_p(p1, s1, s2, p2, r)
        update_p(p2, s2, s1, p1, r)

    # --- PASS 2: Calculate SoS (Opponent Win % & Opponent Avg VP) ---
    for name, data in stats.items():
        opp_win_pct_sum = 0
        opp_vp_sum = 0
        valid_opps = 0
        
        for opp_name in data["opponents"]:
            if opp_name in stats:
                opp = stats[opp_name]
                games = opp["games_played"]
                if games > 0:
                    win_pct = opp["wins"] / games
                    opp_win_pct_sum += win_pct
                    opp_vp_sum += (opp["total_vp"] / games) # Avg VP per game
                    valid_opps += 1
        
        if valid_opps > 0:
            data["sos"] = round((opp_win_pct_sum / valid_opps) * 100, 2)
            data["bp_sos"] = round(opp_vp_sum / valid_opps, 2)
        else:
            data["sos"] = 0.0
            data["bp_sos"] = 0.0

    # --- PASS 3: Calculate Extended SoS (Avg of Opponents' SoS) ---
    for name, data in stats.items():
        ext_sos_sum = 0
        ext_bp_sos_sum = 0
        valid_opps = 0
        
        for opp_name in data["opponents"]:
            if opp_name in stats:
                ext_sos_sum += stats[opp_name]["sos"]
                ext_bp_sos_sum += stats[opp_name]["bp_sos"]
                valid_opps += 1
        
        if valid_opps > 0:
            data["ext_sos"] = round(ext_sos_sum / valid_opps, 2)
            data["ext_bp_sos"] = round(ext_bp_sos_sum / valid_opps, 2)
        else:
            data["ext_sos"] = 0.0
            data["ext_bp_sos"] = 0.0

    # --- SORTING ---
    sorted_players = sorted(
        stats.values(), 
        key=lambda x: (
            x["wins"], 
            x["total_vp"], 
            x["sos"], 
            x["first_loss_round"] if x["first_loss_round"] != 999 else evt["event_info"]["rounds"] + 1,
            x["vp_diff"]
        ), 
        reverse=True
    )

    return sorted_players

@app.post("/events/{event_id}/players")
def add_player(event_id: str, player: PlayerInput):
    evt = get_event(event_id)
    if evt["round"] > 0:
        raise HTTPException(status_code=400, detail="Cannot add players after start")
        
    evt["players"].append({
        "name": player.name, "army": player.army, "dropped": False, "flagged": False, "checked_in": False
    })
    save_db()
    return {"message": "Player added"}

@app.post("/events/{event_id}/players/status")
def update_status(event_id: str, update: PlayerStatusUpdate):
    evt = get_event(event_id)
    for p in evt["players"]:
        if p["name"] == update.name:
            if update.action == "checkin": p["checked_in"] = not p.get("checked_in", False)
            if update.action == "drop": p["dropped"] = not p.get("dropped", False)
            if update.action == "flag": p["flagged"] = not p.get("flagged", False)
            save_db()
            return {"message": "Updated"}
    raise HTTPException(status_code=404, detail="Player not found")

@app.post("/events/{event_id}/pairings/generate")
def generate_pairings(event_id: str):
    evt = get_event(event_id)
    
    if evt["round"] >= evt["event_info"]["rounds"]:
        raise HTTPException(status_code=400, detail="Max rounds reached")
    if evt["open_matches"] > 0:
        raise HTTPException(status_code=400, detail="Matches pending")

    evt["round"] += 1
    
    active_players = [p for p in evt["players"] if not p.get("dropped", False)]
    
    # Simple pairing Logic (Sort by Wins/VP)
    player_scores = {p["name"]: 0 for p in active_players}
    for m in evt["match_history"]:
        if m["player1"] in player_scores: player_scores[m["player1"]] += m["score1"]
        if m["player2"] in player_scores and m["player2"] != "BYE": player_scores[m["player2"]] += m["score2"]
        
    random.shuffle(active_players)
    active_players.sort(key=lambda p: player_scores.get(p["name"], 0), reverse=True)
    
    new_pairings = []
    while len(active_players) > 1:
        p1 = active_players.pop(0)
        opponent = None
        opponent_index = -1
        for i, cand in enumerate(active_players):
            if not has_played(evt["match_history"], p1["name"], cand["name"]):
                opponent = cand
                opponent_index = i
                break
        if not opponent:
            opponent = active_players[0]
            opponent_index = 0
        active_players.pop(opponent_index)
        new_pairings.append({
            "player1": p1["name"], "army1": p1["army"],
            "player2": opponent["name"], "army2": opponent["army"]
        })

    if len(active_players) == 1:
        bye = active_players.pop(0)
        evt["match_history"].append({
            "player1": bye["name"], "army1": bye["army"], "score1": 100,
            "player2": "BYE", "army2": "N/A", "score2": 0,
            "round": evt["round"]
        })

    evt["pairings"] = new_pairings
    evt["open_matches"] = len(new_pairings)
    save_db()
    return evt["pairings"]

@app.get("/events/{event_id}/pairings")
def get_pairings(event_id: str, round_num: Optional[int] = None):
    evt = get_event(event_id)
    current = evt["round"]
    
    # If no round specified, default to current
    target = round_num if round_num is not None else current

    # If asking for the active round, return the 'pairings' list enriched with existing scores
    if target == current:
        enriched_pairings = []
        for p in evt["pairings"]:
            p_out = p.copy()
            # Try to find a score in match_history for this round
            for m in evt["match_history"]:
                if m.get("round") == current:
                    # Check match match (A vs B or B vs A)
                    if (m["player1"] == p["player1"] and m["player2"] == p["player2"]):
                        p_out["score1"] = m["score1"]
                        p_out["score2"] = m["score2"]
                        break
                    elif (m["player1"] == p["player2"] and m["player2"] == p["player1"]):
                        p_out["score1"] = m["score2"]
                        p_out["score2"] = m["score1"]
                        break
            enriched_pairings.append(p_out)
        return enriched_pairings
    
    # If asking for a past round, reconstruct from match_history
    history_matches = [m for m in evt["match_history"] if m["round"] == target]
    return history_matches

@app.post("/events/{event_id}/results")
def submit_result(event_id: str, result: MatchResult):
    evt = get_event(event_id)
    current_round = evt["round"]
    
    # 1. Check if a match for these players in this round already exists
    match_found = False
    for m in evt["match_history"]:
        if m.get("round", 0) == current_round:
            # Check if players match (checking both directions just in case)
            if (m["player1"] == result.player1_name and m["player2"] == result.player2_name) or \
               (m["player1"] == result.player2_name and m["player2"] == result.player1_name):
                
                # UPDATE EXISTING SCORE
                m["score1"] = result.player1_score
                m["score2"] = result.player2_score
                # Ensure the names match the scores orientation
                m["player1"] = result.player1_name
                m["player2"] = result.player2_name
                match_found = True
                break
    
    # 2. If no existing match found, create a new one
    if not match_found:
        p1_army, p2_army = "Unknown", "Unknown"
        for p in evt["players"]:
            if p["name"] == result.player1_name: p1_army = p["army"]
            if p["name"] == result.player2_name: p2_army = p["army"]
            
        evt["match_history"].append({
            "player1": result.player1_name, "army1": p1_army, "score1": result.player1_score,
            "player2": result.player2_name, "army2": p2_army, "score2": result.player2_score,
            "round": current_round
        })
        
        if evt["open_matches"] > 0:
            evt["open_matches"] -= 1
            
    save_db()
    return {"message": "Saved"}

@app.post("/events/{event_id}/reset")
def reset_event(event_id: str):
    evt = get_event(event_id)
    evt["players"] = []
    evt["match_history"] = []
    evt["pairings"] = []
    evt["round"] = 0
    evt["open_matches"] = 0
    save_db()
    return {"message": "Reset"}

@app.get("/events/{event_id}/export")
def export_results(event_id: str):
    evt = get_event(event_id)
    
    # Reuse get_players logic to get sorted stats
    players_data = get_players(event_id)
    
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Header
    writer.writerow(["Rank", "Player Name", "Faction", "Wins", "Losses", "Draws", "Total VP", "Wins SoS", "Battle Points SoS", "Ext Wins SoS", "Ext BP SoS"])
    
    # Rows
    for i, p in enumerate(players_data):
        writer.writerow([
            i + 1,
            p["name"],
            p["army"],
            p["wins"],
            p["losses"],
            p["draws"],
            p["total_vp"],
            p["sos"],
            p["bp_sos"],
            p["ext_sos"],
            p["ext_bp_sos"]
        ])
    
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=results_{event_id}.csv"}
    )