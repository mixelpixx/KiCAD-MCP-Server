<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE eagle SYSTEM "eagle.dtd">
<!--
  Small Eagle 9.6 schematic/board pair for the Eagle import tests
  (mixfix.sch + mixfix.brd).  It covers:
  - U1: a pin mapped to two pads (VIN -> pad="1 1_B") and a library MPN
  - IC1: deviceset "74*00", technology LS, device N, no value (Eagle shows 74LS00N)
  - R1 / C1: two libraries ("rcl" and "alt") that both have a package named 0603,
    with different pads
  - GND: a named net with no label;  VIN: a named net with a label;
    N$1: an auto-named net;  N$2: an auto-named net in two segments
-->
<eagle version="9.6.2">
  <drawing>
    <settings>
      <setting alwaysvectorfont="no"/>
    </settings>
    <grid distance="0.1" unitdist="inch" unit="inch" multiple="1" display="yes" altdistance="0.01" altunitdist="inch" altunit="inch"/>
    <layers>
      <layer number="1" name="Top" color="4" fill="1" visible="yes" active="yes"/>
      <layer number="16" name="Bottom" color="1" fill="1" visible="yes" active="yes"/>
      <layer number="20" name="Dimension" color="24" fill="1" visible="yes" active="yes"/>
      <layer number="21" name="tPlace" color="7" fill="1" visible="yes" active="yes"/>
      <layer number="25" name="tNames" color="7" fill="1" visible="yes" active="yes"/>
      <layer number="27" name="tValues" color="7" fill="1" visible="yes" active="yes"/>
      <layer number="29" name="tStop" color="7" fill="3" visible="no" active="yes"/>
      <layer number="31" name="tCream" color="7" fill="4" visible="no" active="yes"/>
      <layer number="51" name="tDocu" color="7" fill="1" visible="yes" active="yes"/>
      <layer number="91" name="Nets" color="2" fill="1" visible="yes" active="yes"/>
      <layer number="93" name="Pins" color="2" fill="1" visible="no" active="yes"/>
      <layer number="94" name="Symbols" color="4" fill="1" visible="yes" active="yes"/>
      <layer number="95" name="Names" color="7" fill="1" visible="yes" active="yes"/>
      <layer number="96" name="Values" color="7" fill="1" visible="yes" active="yes"/>
    </layers>
    <schematic xreflabel="%F%N/%S.%C%R" xrefpart="/%S.%C%R">
      <libraries>
        <library name="mylib">
          <packages>
            <package name="QFN3">
              <smd name="1" x="-0.8" y="0.5" dx="0.6" dy="0.4" layer="1"/>
              <smd name="1_B" x="-0.8" y="-0.5" dx="0.6" dy="0.4" layer="1"/>
              <smd name="2" x="0.8" y="0" dx="0.6" dy="0.4" layer="1"/>
            </package>
          </packages>
          <symbols>
            <symbol name="CHIP">
              <wire x1="-5.08" y1="2.54" x2="5.08" y2="2.54" width="0.254" layer="94"/>
              <wire x1="5.08" y1="2.54" x2="5.08" y2="-2.54" width="0.254" layer="94"/>
              <wire x1="5.08" y1="-2.54" x2="-5.08" y2="-2.54" width="0.254" layer="94"/>
              <wire x1="-5.08" y1="-2.54" x2="-5.08" y2="2.54" width="0.254" layer="94"/>
              <text x="-5.08" y="3.048" size="1.778" layer="95">&gt;NAME</text>
              <text x="-5.08" y="-5.08" size="1.778" layer="96">&gt;VALUE</text>
              <pin name="VIN" x="-7.62" y="0" length="short" direction="pas"/>
              <pin name="OUT" x="7.62" y="0" length="short" direction="out" rot="R180"/>
            </symbol>
          </symbols>
          <devicesets>
            <deviceset name="CHIP" prefix="U">
              <gates>
                <gate name="G$1" symbol="CHIP" x="0" y="0"/>
              </gates>
              <devices>
                <device name="" package="QFN3">
                  <connects>
                    <connect gate="G$1" pin="VIN" pad="1 1_B"/>
                    <connect gate="G$1" pin="OUT" pad="2"/>
                  </connects>
                  <technologies>
                    <technology name="">
                      <attribute name="MPN" value="CHIP123"/>
                    </technology>
                  </technologies>
                </device>
              </devices>
            </deviceset>
          </devicesets>
        </library>
        <library name="rcl">
          <packages>
            <package name="0603">
              <smd name="1" x="-0.85" y="0" dx="1.1" dy="1" layer="1"/>
              <smd name="2" x="0.85" y="0" dx="1.1" dy="1" layer="1"/>
            </package>
          </packages>
          <symbols>
            <symbol name="R">
              <wire x1="-2.54" y1="0.889" x2="2.54" y2="0.889" width="0.254" layer="94"/>
              <wire x1="2.54" y1="0.889" x2="2.54" y2="-0.889" width="0.254" layer="94"/>
              <wire x1="2.54" y1="-0.889" x2="-2.54" y2="-0.889" width="0.254" layer="94"/>
              <wire x1="-2.54" y1="-0.889" x2="-2.54" y2="0.889" width="0.254" layer="94"/>
              <text x="-2.54" y="1.4986" size="1.778" layer="95">&gt;NAME</text>
              <text x="-2.54" y="-3.302" size="1.778" layer="96">&gt;VALUE</text>
              <pin name="1" x="-5.08" y="0" visible="off" length="short" direction="pas" swaplevel="1"/>
              <pin name="2" x="5.08" y="0" visible="off" length="short" direction="pas" swaplevel="1" rot="R180"/>
            </symbol>
          </symbols>
          <devicesets>
            <deviceset name="R-EU_" prefix="R" uservalue="yes">
              <gates>
                <gate name="G$1" symbol="R" x="0" y="0"/>
              </gates>
              <devices>
                <device name="R0603" package="0603">
                  <connects>
                    <connect gate="G$1" pin="1" pad="1"/>
                    <connect gate="G$1" pin="2" pad="2"/>
                  </connects>
                  <technologies>
                    <technology name=""/>
                  </technologies>
                </device>
              </devices>
            </deviceset>
          </devicesets>
        </library>
        <library name="alt">
          <packages>
            <package name="0603">
              <smd name="1" x="-0.75" y="0" dx="0.8" dy="0.8" layer="1"/>
              <smd name="2" x="0.75" y="0" dx="0.8" dy="0.8" layer="1"/>
            </package>
          </packages>
          <symbols>
            <symbol name="C">
              <wire x1="-0.635" y1="1.27" x2="-0.635" y2="-1.27" width="0.254" layer="94"/>
              <wire x1="0.635" y1="1.27" x2="0.635" y2="-1.27" width="0.254" layer="94"/>
              <text x="-2.54" y="1.778" size="1.778" layer="95">&gt;NAME</text>
              <text x="-2.54" y="-3.556" size="1.778" layer="96">&gt;VALUE</text>
              <pin name="1" x="-2.54" y="0" visible="off" length="short" direction="pas" swaplevel="1"/>
              <pin name="2" x="2.54" y="0" visible="off" length="short" direction="pas" swaplevel="1" rot="R180"/>
            </symbol>
          </symbols>
          <devicesets>
            <deviceset name="C-EU" prefix="C" uservalue="yes">
              <gates>
                <gate name="G$1" symbol="C" x="0" y="0"/>
              </gates>
              <devices>
                <device name="C0603" package="0603">
                  <connects>
                    <connect gate="G$1" pin="1" pad="1"/>
                    <connect gate="G$1" pin="2" pad="2"/>
                  </connects>
                  <technologies>
                    <technology name=""/>
                  </technologies>
                </device>
              </devices>
            </deviceset>
          </devicesets>
        </library>
        <library name="74xx">
          <packages>
            <package name="SOT3">
              <smd name="1" x="-0.95" y="-1" dx="0.6" dy="0.7" layer="1"/>
              <smd name="2" x="0.95" y="-1" dx="0.6" dy="0.7" layer="1"/>
              <smd name="3" x="0" y="1" dx="0.6" dy="0.7" layer="1"/>
            </package>
          </packages>
          <symbols>
            <symbol name="BUF">
              <wire x1="-2.54" y1="2.54" x2="-2.54" y2="-2.54" width="0.254" layer="94"/>
              <wire x1="-2.54" y1="-2.54" x2="2.54" y2="0" width="0.254" layer="94"/>
              <wire x1="2.54" y1="0" x2="-2.54" y2="2.54" width="0.254" layer="94"/>
              <text x="-2.54" y="3.048" size="1.778" layer="95">&gt;NAME</text>
              <text x="-2.54" y="-5.08" size="1.778" layer="96">&gt;VALUE</text>
              <pin name="A" x="-5.08" y="0" length="short" direction="in"/>
              <pin name="Y" x="5.08" y="0" length="short" direction="out" rot="R180"/>
            </symbol>
          </symbols>
          <devicesets>
            <deviceset name="74*00" prefix="IC">
              <gates>
                <gate name="A" symbol="BUF" x="0" y="0"/>
              </gates>
              <devices>
                <device name="N" package="SOT3">
                  <connects>
                    <connect gate="A" pin="A" pad="1"/>
                    <connect gate="A" pin="Y" pad="2"/>
                  </connects>
                  <technologies>
                    <technology name="LS"/>
                    <technology name="HCT"/>
                  </technologies>
                </device>
              </devices>
            </deviceset>
          </devicesets>
        </library>
      </libraries>
      <parts>
        <part name="U1" library="mylib" deviceset="CHIP" device="" value="CHIP"/>
        <part name="R1" library="rcl" deviceset="R-EU_" device="R0603" value="10k"/>
        <part name="C1" library="alt" deviceset="C-EU" device="C0603" value="100n"/>
        <part name="IC1" library="74xx" deviceset="74*00" device="N" technology="LS"/>
      </parts>
      <sheets>
        <sheet>
          <instances>
            <instance part="U1" gate="G$1" x="20.32" y="50.8"/>
            <instance part="R1" gate="G$1" x="40.64" y="50.8"/>
            <instance part="C1" gate="G$1" x="38.1" y="30.48"/>
            <instance part="IC1" gate="A" x="20.32" y="10.16"/>
          </instances>
          <busses>
          </busses>
          <nets>
            <net name="N$1" class="0">
              <segment>
                <pinref part="U1" gate="G$1" pin="OUT"/>
                <pinref part="R1" gate="G$1" pin="1"/>
                <wire x1="27.94" y1="50.8" x2="35.56" y2="50.8" width="0.1524" layer="91"/>
              </segment>
            </net>
            <net name="GND" class="0">
              <segment>
                <pinref part="R1" gate="G$1" pin="2"/>
                <pinref part="C1" gate="G$1" pin="2"/>
                <wire x1="45.72" y1="50.8" x2="50.8" y2="50.8" width="0.1524" layer="91"/>
                <wire x1="50.8" y1="50.8" x2="50.8" y2="30.48" width="0.1524" layer="91"/>
                <wire x1="50.8" y1="30.48" x2="40.64" y2="30.48" width="0.1524" layer="91"/>
              </segment>
            </net>
            <net name="VIN" class="0">
              <segment>
                <pinref part="U1" gate="G$1" pin="VIN"/>
                <pinref part="C1" gate="G$1" pin="1"/>
                <wire x1="12.7" y1="50.8" x2="7.62" y2="50.8" width="0.1524" layer="91"/>
                <wire x1="7.62" y1="50.8" x2="7.62" y2="30.48" width="0.1524" layer="91"/>
                <wire x1="7.62" y1="30.48" x2="35.56" y2="30.48" width="0.1524" layer="91"/>
                <label x="17.78" y="30.48" size="1.778" layer="95"/>
              </segment>
            </net>
            <net name="N$2" class="0">
              <segment>
                <pinref part="IC1" gate="A" pin="A"/>
                <wire x1="15.24" y1="10.16" x2="7.62" y2="10.16" width="0.1524" layer="91"/>
              </segment>
              <segment>
                <pinref part="IC1" gate="A" pin="Y"/>
                <wire x1="25.4" y1="10.16" x2="33.02" y2="10.16" width="0.1524" layer="91"/>
              </segment>
            </net>
          </nets>
        </sheet>
      </sheets>
    </schematic>
  </drawing>
</eagle>
